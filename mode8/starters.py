"""mode8.starters: one-call genre starter projects, each with a playable Godot 4 demo scene.

:func:`scaffold_project` turns an empty (or existing) directory into a ready-to-edit Mode 8 project
for one of :data:`TEMPLATES`, built from Mode 8's deterministic CPU generators plus the curated
generated heroes and enemies shipped in ``mode8/starter_art`` (round-2 decision D1) -- no ComfyUI, no
network, byte-identical files on every run::

    from mode8.starters import scaffold_project
    report = scaffold_project("my_game", "platformer")
    # {"project_root", "template", "palette", "assets", "godot", "preview", "readme", "next", ...}

Templates (one palette each; every scene is lit from the top left and drawn 1:1 on its tile grid)
-------------------------------------------------------------------------------------------------
* ``platformer`` / ``nes_master_gothic``: a knight in a castle hall. Grass-topped ground (side-view
  autotile with weighted variants), a staircase up to a raised floor, a stone shelf on corbels with
  coins, pillars from floor to ceiling, torches on brackets that light the wall around them, a slime
  that hops along its patrol, a chest and a crate.
* ``topdown`` / ``snes_16bit_overworld``: a 3/4 top-down hero on a meadow path: grass-over-dirt and
  grass-over-water transition sets (a shoreline with moving foam), oak, pine, birch and a sapling, a
  bush, a rock, flowers, a signpost and a chest, every prop and actor on a contact shadow, a slime
  patrol.
* ``isometric`` / ``isometric_terracotta``: a 2:1 village green on 40x20 iso grass and paving (weighted
  variants, no tile contour): a pitched-roof house, iso trees, a crate, a chest, contact shadows, the
  hero and a slime patrol.
* ``scifi`` / ``cyberpunk_neon``: a mech in a station hall: hazard-striped decks over hull plates,
  stairs, a catwalk between two pipes, vents, a bulkhead door, wall lights that light the panels, a
  plasma blob patrol and cargo crates. No stone, no wood.

Life: every actor breathes (a 4-frame idle), wall fixtures flicker together with the pool of light
they cast (palette-locked: the lit wall pixels step up the palette's own ramps), the enemy waits and
then patrols (a slime moves only while it is in the air, so its feet never slide), the player walks,
jumps (side view) and attacks.

Layout inside the project
-------------------------
* ``mode8.toml`` (``default_palette`` = the template palette) and ``palettes/<palette>.gpl``. A
  template that dims part of the scene also writes ``palettes/<palette>_<variant>.gpl``: the SAME
  colors with other ``#ramp`` assignments, so the frame stays one palette.
* ``assets/<name>/`` -- one journaled asset per sprite, tile and prop (a ``create_asset`` history
  entry each). Character assets keep their pose blockout as ``draft.png`` (``mode8 gen --draft`` can
  repaint it), the curated master as ``master.png`` and derived ``frames/*.png``. Tile and prop
  assets record ``tile_kind`` (and ``tile_size``); UI pieces record ``ui``. Every sidecar records
  ``starter``; a curated master also records ``starter_art`` (its manifest id).
* ``godot/`` -- a runnable Godot 4 project (``godot -e --path godot`` opens it and imports the art; then
  ``godot --path godot`` plays it): ``project.godot`` (pixel-correct: nearest filter, integer scaling,
  pixel snap), ``main.tscn`` (TileMapLayers you can paint, the hero with ``player.gd``, the enemy with
  ``enemy.gd``, props, lights, shadows, a HUD), and ``art/`` holding what ``mode8 export`` / ``mode8
  ui`` / ``mode8 font`` write: ``art/<actor>/`` SpriteFrames + scene, ``art/tiles/tiles.tres`` (TileSet
  with collision, terrains and weighted variants), ``art/props/*.png``, ``art/shadows/*.png`` (contact
  shadow decals), ``art/lights/*.png`` (light pools), ``art/ui/`` (Theme) and ``art/font/``.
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

import json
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
from .anim import AIRBORNE_ANIMATIONS, animate_image
from .autotile import BLOB47_BITS, canonical_blob47, generate_autotile
from .boxes import pivot_from_master
from .drafts import ARCHETYPE_INFO, make_draft_image
from .errors import InputError
from .export import export_sprites
from .font import export_font
from .inpaint import _default_facing
from .lint import add_outer_outline, close_interior_black, lint_image
from .pixelize import palette_colors, resolve_palette, srgb_to_oklab
from .project import Mode8Project, _Txn, _now, _validate_actor, _validate_name, init_project
from .tile import (PROP_VARIANTS, SHADOW_KINDS, TERRAIN_VARIANTS, VARIANT_KINDS, WEIGHTED_KINDS, generate_tile_image,
                   make_shadow, variant_weights)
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
#: Process frame at which the golden capture is taken (60 fps): every animation still shows frame 0
#: and the enemy still waits at its start.
CAPTURE_FRAME = 3

# Second-frame animation names for the animated tile kinds: kind -> (animation, fps).
_TILE_ANIMS = {"torch": ("flicker", 6), "sconce": ("flicker", 6), "wall_light": ("flicker", 4),
               "water": ("flow", 4)}
# Side-view level pieces: one-way slabs (collision = the top 3/8 of the cell) and stairs (rise to the right).
_SLAB_KINDS = {"ledge", "ledge_left", "ledge_right", "catwalk"}
_STAIR_KINDS = {"stair_step", "scifi_stair"}
# Pieces that sit at the back and never carry a fixture (S1 fixtures): windows, vents and doors.
_NO_FIXTURE_KINDS = {"window_arch", "door", "vent", "scifi_door"}
#: Variants a piece kind gets when its legend asks for several (uniform), and a weighted terrain (T3's weights).
PIECE_VARIANTS = 3
#: Light pools: how far the light reaches (px) and how much one frame's flicker shrinks it.
LIGHT_FLICKER_PX = 3

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates" / "godot4"

# ---------------------------------------------------------------------------
# Template specs
# ---------------------------------------------------------------------------
# Asset spec: {"name", "gen": "draft"|"tile"|"ui", "source", "art_type"?, "size"?, "palette"?: variant,
#              "variant"?: drawing variant of a prop kind, "role"?: "hero"|"enemy" (curated starter art)}.
# Scene spec: layers of ASCII rows (one char per cell) + things placed by their feet point + a HUD.


def _A(name, gen, source, art_type=None, size=None, palette=None, variant=0, role=None) -> dict:
    return {"name": name, "gen": gen, "source": source, "art_type": art_type, "size": size, "palette": palette,
            "variant": variant, "role": role}


def _iso_floor_rows() -> list[str]:
    """28x28 iso cells: a paved square (cells 12-18 x 11-18) and a road towards the house, on grass."""
    return ["".join("P" if (12 <= x <= 18 and 11 <= y <= 18) or (x < 12 and 14 <= y <= 15) else "G"
                    for x in range(28)) for y in range(28)]


_SIDE_BACK = ["WWWWWWWWWWWWWWW", "WWWWWWWWWWWWWWW", "WWWWWAWWWWWWWAW", "WWWWWWWWWWWWWWW", "WWWWWWWWWWWWWWW",
              "WDWWWWWWWWWWWWW", "WdWWWWWWWWWWWWW", "WWWWWWWWWWWWWWW", "WWWWWWWWWWWWWWW"]
_SIDE_COLUMNS = ["...P...P...P...", "...P...P...P...", "...P...P...P...", "...P...P...P...", "...P...P...P...",
                 "...P...P.......", "...P...P.......", "...............", "..............."]
_SIDE_TERRAIN = ["...............", "...............", "...............", "...............", "....lLr........",
                 ".........S#####", "........S######", "###############", "###############"]

_TEMPLATE_SPECS: dict[str, dict[str, Any]] = {
    "platformer": {
        "palette": "nes_master_gothic",
        "ui_style": "bevel",
        "title": "Gothic Platformer",
        "description": "Side-scrolling platformer: a knight in a castle hall with stairs, a stone shelf, "
                       "torch-lit walls, a hopping slime, a chest and coins.",
        "hero_prompt": "armored knight hero with plumed great helm, kite shield and sword, side view facing right",
        "assets": (
            _A("hero", "draft", "knight_right", "sprite", role="hero"),
            _A("slime", "draft", "slime", "sprite", role="enemy"),
            _A("ground", "tile", "ground_fill", "tile", (32, 32)),
            _A("wall", "tile", "wall_back", "tile", (32, 32)),
            _A("window", "tile", "window_arch", None, (32, 32)),
            _A("pillar", "tile", "pillar", None, (32, 32)),
            _A("ledge_left", "tile", "ledge_left", None, (32, 32)),
            _A("ledge", "tile", "ledge", None, (32, 32)),
            _A("ledge_right", "tile", "ledge_right", None, (32, 32)),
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
                {"name": "Back", "collision": False, "rows": _SIDE_BACK},
                {"name": "Pillars", "collision": False, "rows": _SIDE_COLUMNS},
                {"name": "Terrain", "collision": True, "rows": _SIDE_TERRAIN},
            ],
            "legend": {
                "W": ("tile", "wall", PIECE_VARIANTS), "A": ("tile", "window"), "D": ("tile", "door", "top"),
                "d": ("tile", "door", "bottom"), "P": ("tile", "pillar"), "l": ("tile", "ledge_left"),
                "L": ("tile", "ledge"), "r": ("tile", "ledge_right"), "S": ("tile", "stairs"),
                "#": ("terrain", "ground"),
            },
            "things": [
                {"name": "TorchDoorLeft", "asset": "torch", "kind": "fixture", "at": (20, 196), "light": 24},
                {"name": "TorchDoorRight", "asset": "torch", "kind": "fixture", "at": (76, 196), "light": 24},
                {"name": "TorchChest", "asset": "torch", "kind": "fixture", "at": (456, 124), "light": 24},
                {"name": "Crate", "asset": "crate", "kind": "prop", "x": 108, "on": 7, "solid": True},
                {"name": "Chest", "asset": "chest", "kind": "prop", "x": 452, "on": 5},
                {"name": "Coin1", "asset": "coin", "kind": "pickup", "x": 152, "on": 4},
                {"name": "Coin2", "asset": "coin", "kind": "pickup", "x": 176, "on": 4},
                {"name": "Coin3", "asset": "coin", "kind": "pickup", "x": 200, "on": 4},
                {"name": "Slime", "asset": "slime", "kind": "actor", "x": 410, "on": 5, "facing": -1,
                 "patrol": {"distance": 64, "wait": 1.0}},
                {"name": "Hero", "asset": "hero", "kind": "actor", "x": 176, "on": 7, "player": True},
            ],
            "hud": {"health": (8, 8, 96, 12, 70), "counter": ("coin", 8, 24, "x 03"),
                    "slots": [("potion", 412, 8), ("coin", 444, 8)]},
        },
    },
    "topdown": {
        "palette": "snes_16bit_overworld",
        "ui_style": "rounded",
        "title": "Top-down Adventure",
        "description": "3/4 top-down adventure: a hero on a meadow path with a shoreline, oak, pine and birch "
                       "trees, a signpost, a chest and a slime on patrol.",
        "hero_prompt": "young adventurer hero in a green tunic, 3/4 top-down RPG sprite facing down",
        "assets": (
            _A("hero", "draft", "topdown_hero", "topdown", role="hero"),
            _A("slime", "draft", "slime", "topdown", role="enemy"),
            _A("grass", "tile", "grass", "tile", (32, 32)),
            _A("dirt", "tile", "dirt", "tile", (32, 32)),
            _A("water", "tile", "water", "tile", (32, 32)),
            _A("oak", "tile", "tree", None, (48, 64), variant=0),
            _A("pine", "tile", "tree", None, (48, 64), variant=1),
            _A("birch", "tile", "tree", None, (48, 64), variant=2),
            _A("sapling", "tile", "tree_small", None, (32, 48)),
            _A("bush", "tile", "bush", None, (32, 24)),
            _A("rock", "tile", "rock", None, (24, 20)),
            _A("flower", "tile", "flower", None, (20, 20)),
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
            # One painted terrain map: grass (the upper terrain) over dirt and water (transition sets).
            "terrain": {
                "upper": "grass", "lower": {"d": "dirt", "~": "water"}, "solid": "~",
                "rows": [
                    "~~~~~GGGGddGGGG",
                    "~~~~~~GGGddGGGG",
                    "~~~~~GGGGddGGGG",
                    "~~~~GGGGGdddddd",
                    "G~~~GGGGGdddddd",
                    "GGGGGGGGGddGGGG",
                    "GGGGGGGGGddGGGG",
                    "GGGGGGGGGddGGGG",
                    "GGGGGGGGGddGGGG",
                ],
            },
            "things": [
                {"name": "Oak", "asset": "oak", "kind": "prop", "at": (238, 84), "solid": "base"},
                {"name": "Pine", "asset": "pine", "kind": "prop", "at": (408, 88), "solid": "base"},
                {"name": "Birch", "asset": "birch", "kind": "prop", "at": (56, 258), "solid": "base"},
                {"name": "Sapling", "asset": "sapling", "kind": "prop", "at": (196, 262), "solid": "base"},
                {"name": "Bush", "asset": "bush", "kind": "prop", "at": (130, 220)},
                {"name": "Rock", "asset": "rock", "kind": "prop", "at": (204, 44)},
                {"name": "Flower1", "asset": "flower", "kind": "prop", "at": (176, 100)},
                {"name": "Flower2", "asset": "flower", "kind": "prop", "at": (100, 186)},
                {"name": "Signpost", "asset": "signpost", "kind": "prop", "at": (356, 90), "solid": "base"},
                {"name": "Chest", "asset": "chest", "kind": "prop", "at": (452, 210), "solid": True},
                {"name": "Coin", "asset": "coin", "kind": "pickup", "at": (392, 136)},
                {"name": "Gem", "asset": "gem", "kind": "pickup", "at": (230, 214)},
                {"name": "Slime", "asset": "slime", "kind": "actor", "at": (424, 262), "facing": -1,
                 "patrol": {"distance": 80, "wait": 1.0}},
                {"name": "Hero", "asset": "hero", "kind": "actor", "at": (304, 152), "player": True},
            ],
            "hud": {"hearts": ("heart", 8, 8, 3), "counter": ("coin", 8, 28, "x 12"),
                    "slots": [("gem", 444, 8)]},
        },
    },
    "isometric": {
        "palette": "isometric_terracotta",
        "ui_style": "flat",
        "title": "Isometric Village",
        "description": "2:1 isometric village green on 40x20 tiles: a pitched-roof cottage, trees, a crate, a chest, "
                       "the hero and a slime on patrol.",
        "hero_prompt": "young adventurer hero in a teal tunic with a short sword, 3/4 view RPG sprite facing down",
        "assets": (
            _A("hero", "draft", "topdown_hero", "isometric", role="hero"),
            _A("slime", "draft", "slime", "isometric", role="enemy"),
            _A("grass", "tile", "iso_grass", "isometric", (40, 20)),
            _A("paving", "tile", "iso_paving", "isometric", (40, 20)),
            _A("house", "tile", "iso_house", None, (120, 120)),
            _A("oak", "tile", "iso_tree", None, (30, 42), variant=0),
            _A("pine", "tile", "iso_tree", None, (30, 42), variant=1),
            _A("birch", "tile", "iso_tree", None, (30, 42), variant=2),
            _A("crate", "tile", "iso_crate", None, (26, 26)),
            _A("chest", "tile", "iso_chest", None, (28, 22)),
            _A("bush", "tile", "bush", None, (20, 15)),
            _A("flower", "tile", "flower", None, (14, 14)),
            _A("gem", "tile", "gem", None, (16, 16)),  # the palette has no gold: a coin would read as a biscuit
            _A("potion", "tile", "potion", None, (16, 20)),
        ),
        "scene": {
            "view": "iso",
            "tile": (40, 20),
            "viewport": (480, 270),
            "origin": (240, -155),
            "clear": ("shadow", 0),
            "layers": [{"name": "Floor", "collision": False, "rows": _iso_floor_rows()}],
            "legend": {"P": ("tile", "paving", TERRAIN_VARIANTS), "G": ("tile", "grass", TERRAIN_VARIANTS)},
            "things": [
                {"name": "House", "asset": "house", "kind": "prop", "cell": (9, 16), "footprint": (3, 3),
                 "solid": "footprint"},
                {"name": "Oak", "asset": "oak", "kind": "prop", "cell": (10, 10), "solid": "base"},
                {"name": "Pine", "asset": "pine", "kind": "prop", "cell": (20, 16), "solid": "base"},
                {"name": "Birch", "asset": "birch", "kind": "prop", "cell": (12, 8), "solid": "base"},
                {"name": "Pine2", "asset": "pine", "kind": "prop", "cell": (13, 23), "solid": "base"},
                {"name": "Oak2", "asset": "oak", "kind": "prop", "cell": (21, 11), "solid": "base"},
                {"name": "Crate", "asset": "crate", "kind": "prop", "cell": (17, 11), "solid": True},
                {"name": "Chest", "asset": "chest", "kind": "prop", "cell": (20, 13), "solid": True},
                {"name": "Bush", "asset": "bush", "kind": "prop", "cell": (12, 6)},
                {"name": "Flower1", "asset": "flower", "kind": "prop", "cell": (16, 20)},
                {"name": "Flower2", "asset": "flower", "kind": "prop", "cell": (13, 20)},
                {"name": "Gem", "asset": "gem", "kind": "pickup", "cell": (14, 12)},
                {"name": "Slime", "asset": "slime", "kind": "actor", "cell": (17, 19), "facing": -1,
                 "patrol": {"distance": 64, "wait": 1.0, "axis": (2, 1)}},
                {"name": "Hero", "asset": "hero", "kind": "actor", "cell": (15, 16), "player": True},
            ],
            "hud": {"health": (8, 8, 96, 12, 80), "counter": ("gem", 8, 24, "x 05"),
                    "slots": [("potion", 444, 8)]},
        },
    },
    "scifi": {
        "palette": "cyberpunk_neon",
        "ui_style": "scifi",
        "title": "Sci-fi Station",
        "description": "Side-view sci-fi: a mech in a station hall with hazard-striped decks, stairs, a catwalk "
                       "between pipes, lit wall panels, a plasma blob on patrol and cargo crates.",
        "hero_prompt": "bipedal combat mech with cockpit visor and arm cannon, side view facing right",
        "palette_variants": {
            # Same 24 colors; the back wall uses darker tech/energy ramps so the play layer reads in front.
            "dim": {"tech": [1, 1, 19, 19, 15], "energy": [1, 19, 15]},
        },
        "assets": (
            _A("mech", "draft", "mech_right", "sprite", (64, 64), role="hero"),
            _A("blob", "draft", "slime", "sprite", role="enemy"),
            _A("deck", "tile", "hazard_stripe", None, (32, 32)),
            _A("hull", "tile", "scifi_panel", "tile", (32, 32)),
            _A("wall", "tile", "scifi_panel", "tile", (32, 32), "dim"),
            _A("vent", "tile", "vent", None, (32, 32), "dim"),
            _A("pipe", "tile", "pipe", None, (32, 32)),
            _A("catwalk", "tile", "catwalk", None, (32, 32)),
            _A("stairs", "tile", "scifi_stair", None, (32, 32)),
            _A("door", "tile", "scifi_door", None, (32, 64)),
            _A("wall_light", "tile", "wall_light", None, (16, 20)),
            _A("crate", "tile", "scifi_crate", None, (32, 32)),
            _A("energy_cell", "tile", "energy_cell", None, (16, 24)),
        ),
        "scene": {
            "view": "side",
            "tile": 32,
            "viewport": (480, 270),
            "clear": ("shadow", 0),
            "layers": [
                {"name": "Back", "collision": False, "rows": _SIDE_BACK},
                {"name": "Pillars", "collision": False, "rows": _SIDE_COLUMNS},
                {"name": "Terrain", "collision": True,
                 "rows": [r.replace("l", "c").replace("L", "c").replace("r", "c") for r in _SIDE_TERRAIN]},
            ],
            "legend": {
                "W": ("tile", "wall", TERRAIN_VARIANTS), "A": ("tile", "vent"), "D": ("tile", "door", "top"),
                "d": ("tile", "door", "bottom"), "P": ("tile", "pipe"), "c": ("tile", "catwalk", PIECE_VARIANTS),
                "S": ("tile", "stairs"), "#": ("floor", "deck", "hull"),
            },
            "things": [
                {"name": "LightDoorLeft", "asset": "wall_light", "kind": "fixture", "at": (20, 186), "light": 20},
                {"name": "LightDoorRight", "asset": "wall_light", "kind": "fixture", "at": (76, 186), "light": 20},
                {"name": "LightCrate", "asset": "wall_light", "kind": "fixture", "at": (456, 112), "light": 20},
                {"name": "Crate", "asset": "crate", "kind": "prop", "x": 108, "on": 7, "solid": True},
                {"name": "Cargo", "asset": "crate", "kind": "prop", "x": 456, "on": 5, "solid": True},
                {"name": "Cell1", "asset": "energy_cell", "kind": "pickup", "x": 152, "on": 4},
                {"name": "Cell2", "asset": "energy_cell", "kind": "pickup", "x": 176, "on": 4},
                {"name": "Cell3", "asset": "energy_cell", "kind": "pickup", "x": 200, "on": 4},
                {"name": "Blob", "asset": "blob", "kind": "actor", "x": 406, "on": 5, "facing": -1,
                 "patrol": {"distance": 64, "wait": 1.0}},
                {"name": "Mech", "asset": "mech", "kind": "actor", "x": 176, "on": 7, "player": True},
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


def _tile_wh(scene: dict) -> tuple[int, int]:
    t = scene["tile"]
    return (int(t[0]), int(t[1])) if isinstance(t, tuple) else (int(t), int(t))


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
            "tile_size": list(_tile_wh(scene)),
            "viewport": list(scene["viewport"]),
            "assets": [a["name"] for a in _specs(t)],
            "starter_art": [e["id"] for e in _starter_art_entries(t)],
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


def _palette_rgb(pal_path: str) -> list[tuple[int, int, int]]:
    out: list[tuple[int, int, int]] = []
    for c in palette_colors(pal_path):
        t = tuple(int(v) for v in c)
        if t not in out:
            out.append(t)  # type: ignore[arg-type]
    return out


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


#: Prop kinds T3 draws without a contour; the starters give them the palette's darkest color around the
#: silhouette so every prop and actor in a scene follows one outline policy (D5, S4 outline).
_CONTOUR_KINDS = {"crate", "scifi_crate"}


def _contour(im: Image.Image, pal_path: str) -> Image.Image:
    """`im` with every silhouette-edge pixel (an opaque pixel touching transparency or the canvas border)
    painted the palette's darkest color: a 1 px dark contour inside the sprite."""
    a = np.array(_rgba(im))
    op = a[..., 3] >= 128
    pad = np.pad(op, 1, constant_values=False)
    inner = pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:]
    edge = op & ~inner
    a[edge, :3] = _darkest_color(pal_path)
    return Image.fromarray(a, "RGBA")


def _no_black(im: Image.Image, pal_path: str) -> Image.Image:
    """`im` with opaque #000000 painted the palette's darkest color, unless the palette itself has black (D5)."""
    if (0, 0, 0) in _palette_rgb(pal_path):
        return im
    a = np.array(_rgba(im))
    black = (a[..., 3] > 0) & (a[..., :3] == 0).all(-1)
    if not black.any():
        return im
    a[black, :3] = _darkest_color(pal_path)
    return Image.fromarray(a, "RGBA")


def _no_black_files(folder: Path, pal_path: str) -> None:
    """:func:`_no_black` over every PNG in `folder` (a UI kit written by :func:`mode8.ui.generate_ui`)."""
    for png in sorted(folder.glob("*.png")):
        with Image.open(png) as im:
            src = im.convert("RGBA")
        out = _no_black(src, pal_path)
        if out is not src:
            _fsio.save_image(png, out)


def _curated(template: str, spec: dict) -> dict | None:
    """The shipped curated starter-art entry that replaces this character asset (decision D1), or None."""
    role = spec.get("role")
    if not role:
        return None
    e = starter_art_entry(template, role)
    if e is None or e["status"] != "shipped" or e["starter_asset"] != spec["name"]:
        return None
    if not (STARTER_ART_DIR / e["id"] / "master.png").is_file():
        return None
    return e


def _build(spec: dict, pals: dict[str | None, str], style: str, template: str | None = None) -> dict:
    """Return ``{"master", "draft", "frames", "animations", "rig", "facing", "provenance", "variants", ...}``.

    A character uses the template's curated generated master when one is shipped (``mode8/starter_art``,
    decision D1; its blockout stays the draft) and otherwise its blockout, outlined; it is animated with
    the archetype's built-in rig (``blob`` for slimes). Every blockout master and every frame is passed
    through :func:`_clean`, so starter art lints clean with ``--check-interior-black`` as well as with the
    default rules. ``variants`` holds the extra interchangeable variants of a variant-capable tile kind
    (``mode8 tile --variants``) and ``weights`` their relative probabilities (T3's weights for terrain,
    uniform for pieces), used by the Godot TileSet so large areas show no lattice.
    """
    gen, source, art_type, size = spec["gen"], spec["source"], spec["art_type"], spec["size"]
    pal_path = pals[spec.get("palette")]
    prov: dict = {"art_type": art_type} if art_type else {}
    out: dict = {"draft": None, "frames": None, "animations": None, "rig": None, "facing": None, "variants": [],
                 "weights": None, "kind": source if gen == "tile" else None}
    if gen == "draft":
        entry = _curated(template, spec) if template else None
        if entry is not None:
            with Image.open(STARTER_ART_DIR / entry["id"] / "master.png") as im:
                master = im.convert("RGBA")
            with Image.open(STARTER_ART_DIR / entry["id"] / "draft.png") as im:
                draft = im.convert("RGBA")
            prov["starter_art"] = entry["id"]
            prov["prompt"] = entry["prompt"]
            prov["seed"] = entry.get("chosen_seed", entry["seed"])
        else:
            draft = make_draft_image(source, pal_path, size=tuple(size) if size else None)
            master = _clean(add_outer_outline(draft), pal_path)
        prov["archetype"] = source
        facing = _default_facing(source)
        if facing:
            prov["facing"] = facing
        out.update(master=master, draft=draft)
        rig = (ARCHETYPE_INFO.get(source) or {}).get("rig")
        if rig:
            frames, meta = animate_image(master, rig, facing=facing, archetype=source)
            frames = {fname: _clean(im, pal_path) for fname, im in frames.items()}
            out.update(frames=frames, animations=meta["animations"], rig=rig, facing=meta["facing"])
    elif gen == "tile":
        sz = tuple(size) if size else None
        master, extras, meta = generate_tile_image(source, pal_path, size=sz, variant=int(spec.get("variant") or 0))
        master = _clean(master, pal_path)
        extras = [(n, _clean(im, pal_path)) for n, im in extras or []]
        if source in _CONTOUR_KINDS and meta.get("outline") is None:
            master = _contour(master, pal_path)
            prov["contour"] = "dark"
        prov["tile_kind"] = source
        if size:
            prov["tile_size"] = list(size)
        if spec.get("variant"):
            prov["tile_variant"] = int(spec["variant"])
        out["master"] = master
        if extras and source in _TILE_ANIMS:
            anim, fps = _TILE_ANIMS[source]
            seq = [master] + [im for _, im in extras]
            names = [f"{anim}_{i}" for i in range(len(seq))]
            out.update(frames=dict(zip(names, seq)), rig="tile",
                       animations={anim: {"frames": names, "fps": fps, "loop": True}})
        if source in VARIANT_KINDS and source not in PROP_VARIANTS:  # interchangeable variants for the TileSet
            n = TERRAIN_VARIANTS if source in WEIGHTED_KINDS else PIECE_VARIANTS
            out["variants"] = [_clean(generate_tile_image(source, pal_path, size=sz, variant=v)[0], pal_path)
                               for v in range(1, n)]
            out["weights"] = (list(variant_weights(source, n)) if source in WEIGHTED_KINDS else [1.0] * n)
    elif gen == "ui":
        master, meta = generate_ui_image(source, pal_path, None, style, None)
        master = _no_black(master, pal_path)
        # Same provenance shape as Studio's ``POST /api/assets {ui_kind}``.
        prov["ui"] = {k: meta[k] for k in ("kind", "style", "state", "margins", "content", "min_size")
                      if k in meta}
        out["master"] = master
        states = KIND_STATES.get(source)
        if states:
            frames = {st: _no_black(generate_ui_image(source, pal_path, None, style, st)[0], pal_path) for st in states}
            out.update(frames=frames, rig="ui_states",
                       animations={st: {"frames": [st], "fps": 1, "loop": False} for st in states})
    else:  # pragma: no cover - internal table error
        raise InputError(f"unknown starter generator {gen!r}")
    out["provenance"] = prov
    return out


# ---------------------------------------------------------------------------
# Scene plan: cells, sheets and placed sprites (shared by the preview and main.tscn)
# ---------------------------------------------------------------------------

_DIRS8 = {"n": (0, -1), "ne": (1, -1), "e": (1, 0), "se": (1, 1), "s": (0, 1), "sw": (-1, 1), "w": (-1, 0),
          "nw": (-1, -1)}


def _hash(*parts) -> int:
    return zlib.crc32(repr(parts).encode("utf-8"))


def _pick(weights, *key) -> int:
    """A deterministic weighted choice: index into `weights`, driven by a hash of `key`."""
    w = np.asarray(weights, dtype=float)
    c = np.cumsum(w / w.sum())
    u = (_hash(*key) % 1_000_003) / 1_000_003.0
    return int(min(np.searchsorted(c, u, side="right"), len(w) - 1))


def _rgba(im: Image.Image) -> Image.Image:
    return im if im.mode == "RGBA" else im.convert("RGBA")


class _Sheet:
    """One TileSet atlas source: a PNG of cells plus per-cell tile data."""

    def __init__(self, sid: int, name: str, tile: tuple[int, int]):
        self.id, self.name, self.tile = sid, name, tile
        self.cells: list[Image.Image] = []   # atlas row 0, left to right (strips) unless `image` is set
        self.tiles: list[dict] = []          # tile dicts (atlas, collision, terrain, peering, anim, ...)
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
    if kind in _SLAB_KINDS:
        return [[0, 0], [tw, 0], [tw, th * 3 // 8], [0, th * 3 // 8]], True
    if kind in _STAIR_KINDS:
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


def _terrain_tiles(meta: dict, tid: int, lower_ids: dict[int, int] | None = None, solid_lower: bool = False,
                   collide_upper: bool = False) -> list[dict]:
    """TileSet tile dicts of a generate_autotile sheet: terrain `tid`, peering bits, weights, animation, collision.

    For a two-terrain transition sheet, `lower_ids` maps the sheet's terrain 1 to its id in the TileSet's
    terrain set; the lower tiles collide only when `solid_lower` (water), the upper ones when `collide_upper`.
    """
    frames = int(meta.get("frames", 1) or 1)
    anim = {"columns": int(meta["columns"]), "frames": frames, "fps": 3.0} if frames > 1 else None
    lower = (lower_ids or {}).get(1)
    out = []
    for t in list(meta["tiles"]) + list(meta.get("variants", [])):
        bits = {b: tid for b in t.get("godot_peering", [])}
        if lower is not None:
            bits.update({b: lower for b in t.get("godot_peering_lower", [])})
        out.append({"atlas": tuple(t["atlas"]), "terrain": tid, "peering": bits,
                    "probability": float(t.get("probability", 1.0)), "anim": anim,
                    "collision": t.get("collision") if collide_upper else None})
    for t in meta.get("lower_tiles", []):
        out.append({"atlas": tuple(t["atlas"]), "terrain": lower,
                    "peering": {b: lower for b in t.get("godot_peering_lower", [])},
                    "probability": float(t.get("probability", 1.0)), "anim": anim,
                    "collision": t.get("collision") if solid_lower else None})
    return out


def plan_scene(template: str, built: dict[str, dict], pals: dict[str | None, str]) -> dict:
    """Lay out the template's demo scene from its built assets.

    Returns ``{"view", "tile", "viewport", "origin", "clear", "sheets": [_Sheet], "terrains": [names],
    "layers": [{"name", "collision", "cells": {(x, y): (sheet_id, (ax, ay), alt)}}], "things": [...],
    "lights": [...], "hud": {...}, "stairs", "surfaces"}``. Every coordinate is a viewport pixel; a
    thing's ``x, y`` is its feet point (the node position in ``main.tscn``) and ``pivot`` the pixel of its
    image drawn there. Top-down and isometric things are listed in draw order (Godot's y-sort).
    """
    spec = _TEMPLATE_SPECS[template]
    sc = spec["scene"]
    view = sc["view"]
    tile = _tile_wh(sc)
    tw, th = tile
    pal_path = pals[None]
    clear = _ramp_color(pal_path, *sc["clear"])
    legend = sc.get("legend", {})

    pieces = _Sheet(0, "pieces", tile)
    terrain_sheets: list[_Sheet] = []
    terrain_names: list[str] = []
    piece_cells: dict[tuple, tuple[int, int]] = {}

    def piece(name: str, part=None, variant: int = 0, floor: bool = False) -> tuple[int, int]:
        key = (name, part, variant, floor)
        if key in piece_cells:
            return piece_cells[key]
        b = built[name]
        im = b["master"] if variant == 0 else b["variants"][variant - 1]
        kind = b["kind"]
        if part == "top":
            im = im.crop((0, 0, tw, th))
        elif part == "bottom":
            im = im.crop((0, th, tw, 2 * th))
        data: dict = {"kind": kind}
        if floor:
            data["collision"] = [[0, 0], [tw, 0], [tw, th], [0, th]]
        elif view == "side":
            poly, one_way = _side_collision(kind, tw, th)
            if poly:
                data.update(collision=poly, one_way=one_way)
        if b.get("weights") and part is None:
            data["probability"] = float(b["weights"][variant])
        piece_cells[key] = pieces.add(im, **data)
        return piece_cells[key]

    def variant_of(name: str, count: int, x: int, y: int) -> int:
        b = built[name]
        n = min(count, 1 + len(b["variants"]))
        if n <= 1:
            return 0
        weights = (b.get("weights") or [1.0] * n)[:n]
        return _pick(weights, name, x, y)

    def side_terrain(name: str) -> _Sheet:
        for sh in terrain_sheets:
            if sh.name == name:
                return sh
        b = built[name]
        sheet, meta = generate_autotile(
            b["master"], palette_path=pals[_asset_spec(template, name).get("palette")], layout="blob47",
            view="side", kind=b["kind"], style="auto", extra_bases=b["variants"] or None, weights=b["weights"])
        sh = _Sheet(0, name, tile)
        sh.image = _rgba(sheet)
        sh.meta = meta  # type: ignore[attr-defined]
        tid = len(terrain_names)
        terrain_names.append(name)
        sh.tiles = _terrain_tiles(meta, tid, collide_upper=True)
        terrain_sheets.append(sh)
        return sh

    layers: list[dict] = []
    surfaces: dict[tuple[int, int], int] = {}  # side view: cell -> walkable surface y offset in the cell
    stairs: list[tuple[int, int]] = []
    if view == "top":
        layers = _top_terrain_layers(template, sc["terrain"], built, pals, tile, terrain_sheets, terrain_names)
    for layer in sc.get("layers", []):
        rows = layer["rows"]
        cells: dict = {}

        def code_at(x, y, rows=rows):
            y = min(max(y, 0), len(rows) - 1)  # the level continues past the screen edges
            x = min(max(x, 0), len(rows[0]) - 1)
            return rows[y][x]

        stair_codes = {c for c, e in legend.items() if e[0] == "tile" and built[e[1]]["kind"] in _STAIR_KINDS}
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch == ".":
                    continue
                entry = legend[ch]
                if entry[0] == "terrain":
                    name = entry[1]
                    sh = side_terrain(name)
                    same = {c for c, e in legend.items() if e[:2] == ("terrain", name)}
                    solidish = same | stair_codes
                    m = 0
                    for d, (dx, dy) in _DIRS8.items():
                        if code_at(x + dx, y + dy) in solidish:
                            m |= BLOB47_BITS[d]
                    m = canonical_blob47(m)
                    ax, ay = sh.meta["mask_to_tile"][str(m)]  # type: ignore[attr-defined]
                    variants = sh.meta.get("variants") or []  # type: ignore[attr-defined]
                    if m == 255 and variants:
                        full = next(t for t in sh.meta["tiles"] if t["mask"] == 255)  # type: ignore[attr-defined]
                        cands = [full] + list(variants)
                        k = _pick([t.get("probability", 1.0) for t in cands], name, x, y)
                        ax, ay = cands[k]["atlas"]
                    cells[(x, y)] = (sh, (int(ax), int(ay)), 0)
                    if not (m & BLOB47_BITS["n"]):
                        rows_op = _opaque_rows(sh.cell_image((ax, ay)))
                        col = next(t for t in sh.tiles if tuple(t["atlas"]) == (ax, ay)).get("collision")
                        surfaces[(x, y)] = int(min(p[1] for p in col)) if col else int(np.argmax(rows_op))
                elif entry[0] == "floor":  # pieces with full collision: a top piece where the floor is exposed
                    _, top, fill = entry
                    exposed = code_at(x, y - 1) != ch and code_at(x, y - 1) not in stair_codes and y > 0
                    name = top if exposed else fill
                    cell = piece(name, None, variant_of(name, TERRAIN_VARIANTS, x, y), floor=True)
                    cells[(x, y)] = (pieces, cell, 0)
                    if exposed:
                        surfaces[(x, y)] = 0
                else:
                    _, name, *rest = entry
                    count = rest[0] if rest and isinstance(rest[0], int) else 1
                    part = rest[0] if rest and isinstance(rest[0], str) else None
                    cell = piece(name, part, variant_of(name, count, x, y) if part is None else 0)
                    cells[(x, y)] = (pieces, cell, 0)
                    kind = built[name]["kind"]
                    if view == "side" and layer["collision"]:
                        if kind in _SLAB_KINDS:
                            surfaces[(x, y)] = 0
                        elif kind in _STAIR_KINDS:
                            stairs.append((x, y))
        layers.append({"name": layer["name"], "collision": bool(layer["collision"]), "cells": cells})

    # Sheet ids: the pieces first (when used), then the terrains, in the order they were made.
    sheets = ([pieces] if pieces.cells else []) + terrain_sheets
    for i, sh in enumerate(sheets):
        sh.id = i
    for layer in layers:
        layer["cells"] = {xy: (sh.id, cell, alt) for xy, (sh, cell, alt) in layer["cells"].items()}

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
        kind = b.get("kind")
        shadow = None
        if view != "side" and (t["kind"] == "actor" or kind in SHADOW_KINDS):
            shadow = _rgba(make_shadow(im, kind if t["kind"] != "actor" else None, pal_path))
        thing = {
            "name": t["name"], "asset": t["asset"], "kind": t["kind"], "x": int(fx), "y": int(fy),
            "image": im, "pivot": (int(px), int(py)), "facing": int(t.get("facing", 1)),
            "player": bool(t.get("player")), "solid": t.get("solid", False), "cell": t.get("cell"),
            "footprint": t.get("footprint"), "rigged": bool(b.get("frames")) and b.get("rig") not in ("tile",),
            "animated": bool(b.get("frames")), "shadow": shadow, "light": t.get("light"),
            "patrol": _patrol(t, b) if t.get("patrol") else None, "tile_kind": kind,
            "fps": next(iter((b.get("animations") or {}).values()), {}).get("fps"),
        }
        things.append(thing)
    if view != "side":
        things.sort(key=lambda t: (t["y"], t["x"]))
    plan = {
        "template": template, "view": view, "tile": tile, "viewport": tuple(sc["viewport"]), "origin": origin,
        "clear": clear, "sheets": sheets, "terrains": terrain_names, "layers": layers, "things": things,
        "hud": sc["hud"], "stairs": sorted(stairs), "surfaces": surfaces, "lights": [],
    }
    if view == "side":
        plan["lights"] = _light_pools(plan, pal_path)
    return plan


def _top_terrain_layers(template: str, terrain: dict, built: dict, pals: dict, tile: tuple[int, int],
                        terrain_sheets: list, terrain_names: list) -> list[dict]:
    """Top-down ground painted from one code map: the upper terrain over each lower one (transition sets).

    Returns the ``Ground`` layer (upper and walkable lower cells) and one collision layer holding the solid
    lower terrain (``Water``), as plan layers whose cells still hold the sheet objects.
    """
    rows = terrain["rows"]
    upper = terrain["upper"]
    ub = built[upper]
    terrain_names.append(upper)
    sheets: dict[str, _Sheet] = {}
    for code, lower in terrain["lower"].items():
        lb = built[lower]
        sheet, meta = generate_autotile(
            ub["master"], palette_path=pals[None], layout="blob47", kind=ub["kind"], extra_bases=ub["variants"],
            weights=ub["weights"], under=lb["master"], under_kind=lb["kind"], under_bases=lb["variants"],
            under_weights=lb["weights"])
        sh = _Sheet(0, f"{upper}_{lower}", tile)
        sh.image = _rgba(sheet)
        sh.meta = meta  # type: ignore[attr-defined]
        lid = len(terrain_names)
        terrain_names.append(lower)
        sh.tiles = _terrain_tiles(meta, 0, {1: lid}, solid_lower=code == terrain.get("solid"))
        terrain_sheets.append(sh)
        sheets[code] = sh
    H, W = len(rows), len(rows[0])

    def code_at(x, y):
        return rows[min(max(y, 0), H - 1)][min(max(x, 0), W - 1)]

    ground: dict = {}
    solid: dict = {}
    for y in range(H):
        for x in range(W):
            c = rows[y][x]
            if c in sheets:  # a lower terrain cell: one of its weighted plain tiles
                sh = sheets[c]
                lows = sh.meta["lower_tiles"]  # type: ignore[attr-defined]
                k = _pick([t["probability"] for t in lows], c, x, y)
                (solid if c == terrain.get("solid") else ground)[(x, y)] = (sh, tuple(lows[k]["atlas"]), 0)
                continue
            near = [code_at(x + dx, y + dy) for dx, dy in _DIRS8.values()]
            other = next((s for s in sheets if s in near), None)
            sh = sheets[other] if other else next(iter(sheets.values()))
            meta = sh.meta  # type: ignore[attr-defined]
            m = 0
            if other:
                for d, (dx, dy) in _DIRS8.items():
                    if code_at(x + dx, y + dy) != other:
                        m |= BLOB47_BITS[d]
                m = canonical_blob47(m)
            else:
                m = 255
            if m == 255:
                full = next(t for t in meta["tiles"] if t["mask"] == 255)
                cands = [full] + list(meta.get("variants", []))
                k = _pick([t.get("probability", 1.0) for t in cands], upper, x, y)
                atlas = tuple(cands[k]["atlas"])
            else:
                atlas = tuple(meta["mask_to_tile"][str(m)])
            ground[(x, y)] = (sh, atlas, 0)
    solid_name = terrain["lower"].get(terrain.get("solid"), "solid").capitalize()
    return [{"name": "Ground", "collision": False, "cells": ground},
            {"name": solid_name, "collision": True, "cells": solid}]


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


#: How far one hop of a patrolling slime carries it (px); the patrol distance is a whole number of hops.
HOP_PX = 16


def _patrol(t: dict, b: dict) -> dict:
    """Patrol of an enemy: it waits, then moves `distance` px along `axis` and back, forever.

    A hopping actor (its rig has a ``hop`` animation) moves only on the frames that leave the ground, at
    the speed that covers :data:`HOP_PX` per hop, so its feet never slide (A2); anything else walks.
    """
    p = t["patrol"]
    anims = b.get("animations") or {}
    frames = b.get("frames") or {}
    anim = "hop" if "hop" in anims else "walk"
    a = anims[anim]
    fps = float(a["fps"])
    ticks = list(a.get("durations") or [1] * len(a["frames"]))
    ground = int(np.flatnonzero((np.asarray(_rgba(frames[anims["idle"]["frames"][0]]))[..., 3] >= 128).any(1))[-1])
    move = []
    for i, f in enumerate(a["frames"]):
        bottom = int(np.flatnonzero((np.asarray(_rgba(frames[f]))[..., 3] >= 128).any(1))[-1])
        if anim != "hop" or bottom < ground:
            move.append(i)
    seconds = sum(ticks[i] for i in move) / fps
    stride = a.get("stride_px")
    step = HOP_PX if anim == "hop" else (float(stride) if isinstance(stride, (int, float)) and stride > 0 else 32)
    distance = max(int(round(step)), int(round(p["distance"] / step)) * int(round(step)))
    return {"distance": distance, "wait": float(p.get("wait", 1.0)), "axis": tuple(p.get("axis", (1, 0))),
            "animation": anim, "move_frames": move, "speed": round(step / max(seconds, 1e-3), 4),
            "step": step, "airborne": anim in AIRBORNE_ANIMATIONS}


# ---------------------------------------------------------------------------
# Light pools: palette-locked light that a wall fixture casts on the wall behind it
# ---------------------------------------------------------------------------

#: Light colour models: per step, the target shift in OKLab (dL, da, db), the weight of the hue/chroma
#: distance, the largest L jump allowed and the largest hue/chroma travel allowed (a warm flame tints stone
#: brown; a cool lamp keeps metal grey-blue and never turns it magenta or cyan).
_LIGHTS = {
    "warm": {1: (0.05, 0.03, 0.05, 0.8, 0.12, 0.09), 2: (0.12, 0.05, 0.08, 0.8, 0.22, 0.12)},
    "cool": {1: (0.07, -0.005, -0.01, 1.6, 0.16, 0.045), 2: (0.14, -0.01, -0.02, 1.6, 0.24, 0.045)},
}
#: Shape of a light pool: rings are ellipses this much taller than wide; the inner ring's share of the radius.
_LIGHT_SHAPE = {"warm": (0.75, 0.4), "cool": (0.75, 0.0)}


def _lift_map(cols: list[tuple[int, int, int]], steps: int, warmth: str) -> dict[tuple, tuple]:
    """Each palette color -> the palette color one (or two) light steps above it, tinted by the light;
    a color with no such neighbour in the palette stays as it is."""
    lab = srgb_to_oklab(np.array(cols, dtype=float))
    dL, da, db, wc, max_dl, max_ab = _LIGHTS[warmth][steps]
    out = {}
    for i, c in enumerate(cols):
        target = lab[i] + np.array([dL, da, db])
        best, cost = i, None
        for j in range(len(cols)):
            if lab[j, 0] <= lab[i, 0] + 0.015 or lab[j, 0] > lab[i, 0] + max_dl:
                continue
            ab = float(np.hypot(lab[j, 1] - target[1], lab[j, 2] - target[2]))
            if ab > max_ab:
                continue
            d = abs(lab[j, 0] - target[0]) + wc * ab
            if cost is None or d < cost:
                best, cost = j, d
        out[c] = cols[best]
    return out


def _flame_center(im: Image.Image) -> tuple[float, float]:
    """Where the light comes from in a fixture sprite: the middle of the top third of its ink."""
    a = np.asarray(_rgba(im))[..., 3] >= 128
    ys, xs = np.nonzero(a)
    top = ys.min() + max(1, (ys.max() - ys.min() + 1) // 3)
    sel = ys < top
    return float(xs[sel].mean()), float(ys[sel].mean())


def _light_pools(plan: dict, pal_path: str) -> list[dict]:
    """A two-frame light pool per lit wall fixture, drawn over the back layers (under the play layer).

    Inside the inner ring every back-layer pixel steps two palette light steps up, inside the outer ring
    one step; frame 1 shrinks both rings by :data:`LIGHT_FLICKER_PX`, so the pool flickers with the flame.
    Only changed pixels are opaque, and every one is a palette color (S4).
    """
    fixtures = [t for t in plan["things"] if t["kind"] == "fixture" and t.get("light")]
    if not fixtures:
        return []
    back = _draw_layers(plan, [ly for ly in plan["layers"] if not ly["collision"]])
    arr = np.asarray(back)
    cols = _palette_rgb(pal_path)
    # Light falls on the wall, not on the sky behind a window or into a vent.
    unlit = np.zeros(arr.shape[:2], dtype=bool)
    sheets = {s.id: s for s in plan["sheets"]}
    tw, th = plan["tile"]
    for ly in plan["layers"]:
        for (x, y), (sid, cell, _alt) in ly["cells"].items():
            kind = next((t.get("kind") for t in sheets[sid].tiles if tuple(t["atlas"]) == tuple(cell)), None)
            if kind in ("window_arch", "vent"):
                unlit[y * th:(y + 1) * th, x * tw:(x + 1) * tw] = True
    out = []
    for t in fixtures:
        warmth = "cool" if t.get("tile_kind") == "wall_light" else "warm"
        one, two = _lift_map(cols, 1, warmth), _lift_map(cols, 2, warmth)
        fx, fy = _flame_center(t["image"])
        cx = t["x"] - t["pivot"][0] + fx
        cy = t["y"] - t["pivot"][1] + fy
        R = int(t["light"])
        ry = int(R / _LIGHT_SHAPE[warmth][0]) + 1  # the ellipse is taller than wide
        x0, y0 = max(0, int(cx) - R), max(0, int(cy) - ry)
        x1, y1 = min(arr.shape[1], int(cx) + R + 1), min(arr.shape[0], int(cy) + ry + 1)
        yy, xx = np.mgrid[y0:y1, x0:x1]
        squash, inner = _LIGHT_SHAPE[warmth]
        d = np.hypot(xx + 0.5 - cx, (yy + 0.5 - cy) * squash)
        region = arr[y0:y1, x0:x1]
        frames = []
        for f in range(2):
            r_out = R - LIGHT_FLICKER_PX * f
            r_in = r_out * inner
            img = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.uint8)
            for (mask, table) in ((d <= r_out, one), (d <= r_in, two)):
                for yi, xi in zip(*np.nonzero(mask)):
                    c = tuple(int(v) for v in region[yi, xi, :3])
                    if region[yi, xi, 3] < 128 or c not in table or table[c] == c or unlit[y0 + yi, x0 + xi]:
                        continue
                    img[yi, xi, :3] = table[c]
                    img[yi, xi, 3] = 255
            frames.append(Image.fromarray(img, "RGBA"))
        out.append({"name": f"{t['name']}Light", "fixture": t["name"], "asset": t["asset"], "x": x0, "y": y0,
                    "frames": frames, "fps": t.get("fps") or 6})
    return out


def _draw_layers(plan: dict, layers: list[dict]) -> Image.Image:
    """The given tile layers composited at 1x on a transparent canvas the size of the viewport."""
    vw, vh = plan["viewport"]
    img = Image.new("RGBA", (vw, vh), (0, 0, 0, 0))
    sheets = {s.id: s for s in plan["sheets"]}
    tw, th = plan["tile"]
    ox, oy = plan["origin"]
    for layer in layers:
        for (x, y), (sid, cell, _alt) in sorted(layer["cells"].items(), key=lambda kv: (kv[0][1], kv[0][0])):
            im = sheets[sid].cell_image(cell)
            if plan["view"] == "iso":
                cx, cy = _iso_to_px((x, y), plan["tile"], plan["origin"])
                img.alpha_composite(im, (cx - tw // 2, cy - th // 2))
            else:
                img.alpha_composite(im, (ox + x * tw, oy + y * th))
    return img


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
    chars, common, kern = {}, {}, {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kv = dict(re.findall(r"(\w+)=(-?\d+)", line))
        if line.startswith("char "):
            chars[int(kv["id"])] = {k: int(v) for k, v in kv.items()}
        elif line.startswith("common "):
            common = {k: int(v) for k, v in kv.items()}
        elif line.startswith("kerning "):
            kern[(int(kv["first"]), int(kv["second"]))] = int(kv["amount"])
    return {"chars": chars, "common": common, "kerning": kern}


def _draw_label(canvas: Image.Image, font_png: Image.Image, fnt: dict, xy, text: str) -> None:
    """Blit `text` the way a Godot ``Label`` draws a BMFont: glyph quad at (pen + xoffset, top + yoffset), kerned."""
    x, y = xy
    prev = None
    for ch in text:
        g = fnt["chars"].get(ord(ch))
        if g is None:
            continue
        if prev is not None:
            x += fnt.get("kerning", {}).get((prev, ord(ch)), 0)
        if g["width"] and g["height"]:
            glyph = font_png.crop((g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"]))
            canvas.alpha_composite(glyph, (x + g["xoffset"], y + g["yoffset"]))
        x += g["xadvance"]
        prev = ord(ch)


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


def _composite(img: Image.Image, im: Image.Image, xy) -> None:
    """Draw `im` at `xy` like Godot's 2D renderer: binary alpha is copied, a translucent decal blends
    src-over in 8-bit sRGB (``c = src * a + dst * (1 - a)``, rounded to the nearest level)."""
    im = _rgba(im)
    a = np.asarray(im)
    if not ((a[..., 3] > 0) & (a[..., 3] < 255)).any():
        img.alpha_composite(im, (int(xy[0]), int(xy[1])))
        return
    x0, y0 = int(xy[0]), int(xy[1])
    W, H = img.size
    sx0, sy0 = max(0, -x0), max(0, -y0)
    sx1, sy1 = min(im.width, W - x0), min(im.height, H - y0)
    if sx1 <= sx0 or sy1 <= sy0:
        return
    dst = np.asarray(img).copy()
    src = a[sy0:sy1, sx0:sx1].astype(float)
    region = dst[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1].astype(float)
    al = src[..., 3:4] / 255.0
    rgb = np.floor((src[..., :3] / 255.0 * al + region[..., :3] / 255.0 * (1.0 - al)) * 255.0 + 0.5)
    region[..., :3] = rgb
    region[..., 3] = 255.0
    dst[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1] = np.clip(region, 0, 255).astype(np.uint8)
    img.paste(Image.fromarray(dst, "RGBA"))


def render_scene(plan: dict, built: dict, ui: dict) -> Image.Image:
    """Draw the planned scene at 1x exactly as ``main.tscn`` renders it at the capture frame (layers, light
    pools, fixtures, shadows, sprites, HUD)."""
    vw, vh = plan["viewport"]
    img = Image.new("RGBA", (vw, vh), (*plan["clear"], 255))
    things = plan["things"]
    fixtures = [t for t in things if t["kind"] == "fixture"]
    others = [t for t in things if t["kind"] != "fixture"]
    layers = plan["layers"]
    if plan["view"] == "side":
        back = [ly for ly in layers if not ly["collision"]]
        img.alpha_composite(_draw_layers(plan, back))
        for light in plan["lights"]:
            img.alpha_composite(light["frames"][0], (light["x"], light["y"]))
        for t in fixtures:
            img.alpha_composite(t["image"], (t["x"] - t["pivot"][0], t["y"] - t["pivot"][1]))
        img.alpha_composite(_draw_layers(plan, [ly for ly in layers if ly["collision"]]))
        order = [t for t in others if t["kind"] != "actor"] + [t for t in others if t["kind"] == "actor"]
    else:
        img.alpha_composite(_draw_layers(plan, layers))
        for t in [t for t in others if t["kind"] != "actor"] + [t for t in others if t["kind"] == "actor"]:
            if t.get("shadow") is not None:  # static shadows (node Shadows), then the actors' own (z -1)
                _composite(img, t["shadow"], (t["x"] - t["pivot"][0], t["y"] - t["pivot"][1]))
        order = others  # already in y-sort order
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


def _enemy_script(actor_dir: str) -> str:
    text = (_TEMPLATES_DIR / "starter_enemy.gd").read_text(encoding="utf-8")
    return text.replace("res://art/slime/mode8_actor.gd", f"res://{actor_dir}/mode8_actor.gd")


def _tileset_text(tile: tuple[int, int], sheets: list, terrains: list[str], iso: bool = False) -> str:
    """Text of the starter's ``tiles.tres``: one atlas source per sheet (nearest-filtered), one terrain set
    whose peering bits may name another terrain (transition sets), weighted variants, tile animation,
    collision (with one-way slabs)."""
    tw, th = tile
    hx, hy = tw / 2.0, th / 2.0
    ext, subs, body = [], [], []
    for i, sh in enumerate(sheets):
        ext.append(f'[ext_resource type="Texture2D" path="{sh.name}.png" id="{i + 1}_tex"]')
        subs += [f'[sub_resource type="CanvasTexture" id="CanvasTexture_{i}"]',
                 f'diffuse_texture = ExtResource("{i + 1}_tex")', "texture_filter = 1", ""]
        lines = [f'[sub_resource type="TileSetAtlasSource" id="TileSetAtlasSource_{i}"]',
                 f'texture = SubResource("CanvasTexture_{i}")', f"texture_region_size = Vector2i({tw}, {th})"]
        for t in sh.tiles:
            c, r = (int(v) for v in t["atlas"])
            anim = t.get("anim")
            if anim:
                lines += [f"{c}:{r}/animation_separation = Vector2i({anim['columns'] - 1}, 0)",
                          f"{c}:{r}/animation_speed = {_num(anim['fps'])}",
                          f"{c}:{r}/animation_frames_count = {anim['frames']}"]
                lines += [f"{c}:{r}/animation_frame_{k}/duration = 1.0" for k in range(anim["frames"])]
            key = f"{c}:{r}/0"
            lines.append(f"{key} = 0")
            prob = t.get("probability")
            if prob is not None and abs(float(prob) - 1.0) > 1e-9:
                lines.append(f"{key}/probability = {_num(prob)}")
            if terrains and t.get("terrain") is not None:
                lines.append(f"{key}/terrain_set = 0")
                lines.append(f"{key}/terrain = {int(t['terrain'])}")
                for bit, tid in (t.get("peering") or {}).items():
                    lines.append(f"{key}/terrains_peering_bit/{bit} = {int(tid)}")
            if t.get("collision"):
                pts = ", ".join(f"{_num(x - hx)}, {_num(y - hy)}" for x, y in t["collision"])
                lines.append(f"{key}/physics_layer_0/polygon_0/points = PackedVector2Array({pts})")
                if t.get("one_way"):
                    lines.append(f"{key}/physics_layer_0/polygon_0/one_way = true")
        body += lines + [""]
    head = [f'[gd_resource type="TileSet" load_steps={1 + len(ext) + 2 * len(sheets)} format=3]', ""]
    res = ["[resource]"]
    if iso:
        res += ["tile_shape = 1", "tile_layout = 5"]
    res += [f"tile_size = Vector2i({tw}, {th})", "physics_layer_0/collision_layer = 1"]
    if terrains:
        res.append("terrain_set_0/mode = 0")
        for i, name in enumerate(terrains):
            res.append(f'terrain_set_0/terrain_{i}/name = "{name}"')
            hue = (0.25 + 0.3 * i) % 1.0
            res.append(f"terrain_set_0/terrain_{i}/color = Color({_num(hue)}, 0.5, 0.8, 1)")
    res += [f'sources/{sh.id} = SubResource("TileSetAtlasSource_{i}")' for i, sh in enumerate(sheets)]
    return "\n".join(head + ext + [""] + subs + body + res + [""])


def _font_colors(pal_path: str, style: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """HUD text: the kit's lightest frame color with a 1 px outline in the palette's darkest color (D5)."""
    from .ui import ui_ramp

    return tuple(ui_ramp(pal_path, style)["highlight"]), _darkest_color(pal_path)  # type: ignore[return-value]


def _shadow_rel(t: dict) -> str:
    return f"art/shadows/{t['asset']}{'_left' if t['facing'] < 0 else ''}.png"


def _export_art(godot: Path, template: str, plan: dict, built: dict, pals: dict, style: str) -> tuple[dict, list]:
    """Write ``godot/art/**`` (sprites, tiles, props, shadows, lights, UI kit, font); returns ``(ui_info, files)``."""
    files: list[Path] = []
    art = godot / "art"
    pal_path = pals[None]
    # Actors: SpriteFrames + a CharacterBody2D scene each (mode8 export --formats godot,godot_scene).
    done = set()
    for t in plan["things"]:
        name = t["asset"]
        if t.get("shadow") is not None and not (godot / _shadow_rel(t)).exists():
            _write_png(godot / _shadow_rel(t), t["shadow"], files)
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
    for light in plan["lights"]:
        for i, im in enumerate(light["frames"]):
            _write_png(art / "lights" / f"{light['name']}_{i}.png", im, files)
    # Tiles: one atlas PNG per sheet + one TileSet.
    for sh in plan["sheets"]:
        _write_png(art / "tiles" / f"{sh.name}.png", sh.atlas(), files)
    tres = _tileset_text(plan["tile"], plan["sheets"], plan["terrains"], iso=plan["view"] == "iso")
    path = art / "tiles" / "tiles.tres"
    _fsio.write_text(path, tres)
    files.append(path)
    # Font (palette-colored, 1 px outline in the palette's darkest color), then the UI kit themed with it.
    font_dir = art / "font"
    color, outline = _font_colors(pal_path, style)
    frep = export_font(str(font_dir), name=FONT_NAME, color=color, outline=outline)
    files += [Path(f) for f in frep["files"]]
    urep = generate_ui("all", str(art / "ui"), palette=pal_path, style=style, name=UI_KIT_NAME,
                       formats=("png", "json", "godot"), font=str(font_dir / f"{FONT_NAME}.fnt"))
    files += [Path(f) for f in urep["files"]]
    _no_black_files(art / "ui", pal_path)  # one outline policy (D5): the kit's outer lines in the darkest color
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
        color, outline = _font_colors(pals[None], style)
        frep = export_font(str(base / "font"), name=FONT_NAME, color=color, outline=outline)
        urep = generate_ui(["health_bar", "slot_frame"], str(base / "ui"), palette=pals[None], style=style,
                           name=UI_KIT_NAME, formats=("png", "json"), font=None)
        _no_black_files(base / "ui", pals[None])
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
        nodes.extend([f'[node name="{layer["name"]}" type="TileMapLayer" parent="."]'])
        if view != "side":
            nodes.append("z_index = -2")  # under the contact shadows (z -1) and the y-sorted things
        nodes.extend([f"tile_map_data = {gp.tile_map_data(layer['cells'])}", f"tile_set = {tileset}"])
        if view == "iso":  # Godot's diamond-down cell centre is ((x-y)*tw/2 + tw/2, (x+y)*th/2 + th/2)
            nodes.append(f"position = {_vec(plan['origin'][0] - tw // 2, plan['origin'][1])}")
        elif plan["origin"] != (0, 0):
            nodes.append(f"position = {_vec(*plan['origin'])}")
        if not layer["collision"]:
            nodes.append("collision_enabled = false")
        nodes.append("")

    back = [ly for ly in plan["layers"] if not ly["collision"]]
    for layer in plan["layers"]:
        layer_node(layer)
        if view == "side" and back and layer is back[-1]:
            if plan["lights"]:
                nodes += ['[node name="Lights" type="Node2D" parent="."]', ""]
                for light in plan["lights"]:
                    nodes += _light_nodes(light, res, subs)
            if fixtures:
                nodes += ['[node name="Fixtures" type="Node2D" parent="."]', ""]
                for t in fixtures:
                    nodes += _sprite_nodes(t, "Fixtures", res, subs, groups=["fixture"])
    if view != "side":
        static = [t for t in things if t.get("shadow") is not None and t["kind"] != "actor"]
        if static:
            nodes += ['[node name="Shadows" type="Node2D" parent="."]', "z_index = -1", ""]
            for t in static:
                nodes += [f'[node name="{t["name"]}Shadow" type="Sprite2D" parent="Shadows"]',
                          f"position = {_vec(t['x'], t['y'])}", f"texture = {res('Texture2D', _shadow_rel(t))}",
                          "centered = false", f"offset = {_vec(-t['pivot'][0], -t['pivot'][1])}", ""]
        nodes += ['[node name="Things" type="Node2D" parent="."]', "y_sort_enabled = true", ""]
        parent = "Things"
    else:
        nodes += ['[node name="Props" type="Node2D" parent="."]', ""]
        parent = "Props"
    if view == "side":
        for t in things:
            if t["kind"] in ("prop", "pickup"):
                groups = ["prop"] if t["kind"] == "prop" else ["prop", "pickup"]
                nodes += _sprite_nodes(t, parent, res, subs, groups=groups)
        nodes += ['[node name="Actors" type="Node2D" parent="."]', ""]
    for t in things:  # top-down / iso: one y-sorted list, written in draw order
        if t["kind"] in ("prop", "pickup") and view != "side":
            nodes += _sprite_nodes(t, parent, res, subs, groups=["prop"] if t["kind"] == "prop" else ["prop", "pickup"])
            continue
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
        elif t.get("patrol"):
            nodes.append(f'script = {res("Script", "enemy.gd")}')
        if view == "side":
            nodes.append("gravity = 980.0")
        if t["facing"] < 0:
            nodes.append("facing = -1")
        p = t.get("patrol")
        if p and not t["player"]:
            frames = ", ".join(str(i) for i in p["move_frames"])
            nodes += [f"axis = {_vec(*p['axis'])}", f"distance = {_num(p['distance'])}", f"speed = {_num(p['speed'])}",
                      f"wait = {_num(p['wait'])}", f'move_animation = &"{p["animation"]}"',
                      f"move_frames = PackedInt32Array({frames})"]
        nodes.append("")
        if view != "side":  # top-down / iso: collide with the feet only, so actors walk behind tree crowns
            fx, fw = _feet_box(t)
            sid = f"Feet_{t['name']}"
            subs += [f'[sub_resource type="RectangleShape2D" id="{sid}"]', f"size = {_vec(fw, 8)}", ""]
            nodes += [f'[node name="CollisionShape2D" parent="{par}/{t["name"]}"]', f"position = {_vec(fx, -4)}",
                      f'shape = SubResource("{sid}")', ""]
            if t.get("shadow") is not None:
                nodes += [f'[node name="Shadow" type="Sprite2D" parent="{par}/{t["name"]}"]', "z_index = -1",
                          f"texture = {res('Texture2D', _shadow_rel(t))}", "centered = false",
                          f"offset = {_vec(-t['pivot'][0], -t['pivot'][1])}", ""]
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
            # The font texture is drawn in palette colors; a white font colour keeps them exact.
            nodes += [f'[node name="{c["name"]}" type="Label" parent="HUD/Root"]', "layout_mode = 0"] + rect + \
                     ["theme_override_colors/font_color = Color(1, 1, 1, 1)", f'text = "{c["text"]}"', ""]
    head = [f"[gd_scene load_steps={1 + len(ext) + len([s for s in subs if s.startswith('[sub')])} format=3]", ""]
    return "\n".join(head + ext + [""] + subs + nodes)


def _light_nodes(light: dict, res, subs: list[str]) -> list[str]:
    """A light pool: an AnimatedSprite2D whose two frames flicker at the fixture's own rate."""
    sid = f"SpriteFrames_{light['name']}"
    frames = ", ".join(f'{{"duration": 1.0, "texture": {res("Texture2D", f"art/lights/{light["name"]}_{i}.png")}}}'
                       for i in range(len(light["frames"])))
    subs += [f'[sub_resource type="SpriteFrames" id="{sid}"]',
             f'animations = [{{"frames": [{frames}], "loop": true, "name": &"default", '
             f'"speed": {_num(light["fps"])}}}]',
             ""]
    return [f'[node name="{light["name"]}" type="AnimatedSprite2D" parent="Lights" groups=["light"]]',
            f"position = {_vec(light['x'], light['y'])}", f'sprite_frames = SubResource("{sid}")',
            'autoplay = "default"', "centered = false", ""]


def _sprite_nodes(t: dict, parent: str, res, subs: list[str], groups: list[str]) -> list[str]:
    """Nodes for one placed sprite: an instanced animated scene, a Sprite2D, or a StaticBody2D with one."""
    g = ", ".join(f'"{x}"' for x in groups)
    name, asset = t["name"], t["asset"]
    px, py = t["pivot"]
    if t.get("animated") and t["kind"] == "fixture":
        scene = res("PackedScene", f"art/{asset}/{asset}.tscn")
        return [f'[node name="{name}" parent="{parent}" groups=[{g}] instance={scene}]',
                f"position = {_vec(t['x'], t['y'])}", ""]
    tex = res("Texture2D", f"art/props/{asset}.png")
    sprite = ["texture = " + tex, "centered = false", f"offset = {_vec(-px, -py)}"]
    if t.get("facing", 1) < 0:
        sprite.append("flip_h = true")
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


def _mount(t: dict, built: dict) -> list[int] | None:
    """The bracket plate of a wall fixture (sprite pixels ``[x, y, w, h]``): the widest band of rows below the
    flame that is opaque in every frame, so the fixture visibly hangs on the wall (S1 brackets)."""
    b = built[t["asset"]]
    frames = list((b.get("frames") or {"m": b["master"]}).values())
    solid = np.logical_and.reduce([np.asarray(_rgba(f))[..., 3] >= 128 for f in frames])
    if t.get("facing", 1) < 0:
        solid = solid[:, ::-1]
    ys = np.flatnonzero(solid.any(1))
    if not len(ys):
        return None
    start = ys.min() + max(1, (ys.max() - ys.min() + 1) // 3)  # below the flame
    best = None
    for y0 in range(start, ys.max() + 1):
        for y1 in range(y0 + 2, ys.max() + 2):
            band = solid[y0:y1]
            cols = np.flatnonzero(band.all(0))
            if not len(cols):
                break
            # the longest run of columns that are solid on every row of the band
            runs = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
            run = max(runs, key=len)
            area = len(run) * (y1 - y0)
            if len(run) >= 3 and (best is None or area > best[0]):
                best = (area, [int(run[0]), int(y0), int(len(run)), int(y1 - y0)])
    return best[1] if best else None


def check_spec(plan: dict, built: dict | None = None, pal_path: str | None = None) -> dict:
    """Ground truth for the scene check (``tests/godot/starter_check.gd``) of a planned scene.

    Lists every placed thing with its node path in ``main.tscn``, groups, feet point, ink rect and
    opaque feet pixels relative to the feet point, the bracket plate of each wall fixture, the light
    pools, the enemies' patrols, the palette (S4), the layers the checks read, the stairs and a scripted
    walk of the player through the level (stairs climbed or a solid that stops it).
    """
    view = plan["view"]
    tw, th = plan["tile"]
    pieces = next((s for s in plan["sheets"] if s.name == "pieces"), None)
    no_fixture = [list(t["atlas"]) for t in (pieces.tiles if pieces else []) if t.get("kind") in _NO_FIXTURE_KINDS]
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
        thing = {
            "name": t["name"], "path": f"{parent}/{t['name']}", "kind": t["kind"], "groups": groups,
            "x": t["x"], "y": t["y"],
            "ink": [int(xs.min()) - px, int(ys.min()) - py, int(xs.max()) + 1 - px, bottom + 1 - py],
            "feet": [int(x) - px for x in np.flatnonzero(a[bottom])],
        }
        if t["kind"] == "fixture" and built is not None:
            m = _mount(t, built)
            if m:
                thing["mount"] = [m[0] - px, m[1] - py, m[2], m[3]]
        if t.get("patrol"):
            p = t["patrol"]
            thing["patrol"] = {"distance": p["distance"], "axis": list(p["axis"]), "dir": t["facing"],
                               "animation": p["animation"], "move_frames": p["move_frames"], "speed": p["speed"],
                               "wait": p["wait"], "airborne": p["airborne"]}
        if t.get("shadow") is not None:
            thing["shadow"] = _shadow_rel(t)
        things.append(thing)
    spec = {
        "template": plan["template"], "view": view, "tile": [tw, th], "viewport": list(plan["viewport"]),
        "density_unit": tw if view == "iso" else th,
        "density": {"side": [1.5, 2.5], "top": [1.25, 2.5], "iso": [1.0, 2.0]}[view],
        "back_layer": "Back", "no_fixture_cells": no_fixture,
        "solid_layers": [ly["name"] for ly in plan["layers"] if ly["collision"]],
        "floor_layers": [] if view == "side" else [plan["layers"][0]["name"]],
        "stairs": [list(c) for c in plan["stairs"]],
        "things": things,
        "lights": [{"name": lt["name"], "fixture": lt["fixture"], "frames": len(lt["frames"]), "fps": lt["fps"]}
                   for lt in plan["lights"]],
    }
    if pal_path is not None:
        cols = _palette_rgb(pal_path)
        spec["palette"] = Path(pal_path).stem
        spec["palette_colors"] = ["#%02x%02x%02x" % c for c in cols]
        spec["black_allowed"] = (0, 0, 0) in cols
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
        spec["walk"] = {"path": hero_path, "start": [hero["x"], hero["y"]], "actions": ["move_left"], "frames": 150,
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
    """Write ``<root>/godot/`` (project, art, ``main.tscn``, ``player.gd``, ``enemy.gd``).

    Returns ``{"files", "ui"}``."""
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
    enemy = next((t for t in plan["things"] if t.get("patrol") and not t["player"]), None)
    if enemy is not None:
        path = godot / "enemy.gd"
        _fsio.write_text(path, _enemy_script(f"art/{enemy['asset']}"))
        files.append(path)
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
    curated = [b["provenance"]["starter_art"] for b in built.values() if b["provenance"].get("starter_art")]
    art_line = ("The hero and the enemy are curated masters Mode 8 generated from the blockout in their "
                "`draft.png` (MIT, see `mode8/starter_art`); everything else comes from Mode 8's offline "
                "generators." if curated else "Every pixel comes from Mode 8's offline generators.")
    variants = ""
    if spec.get("palette_variants"):
        names = ", ".join(f"`palettes/{spec['palette']}_{v}.gpl`" for v in spec["palette_variants"])
        variants = (f"| {names} | the same colors with other material ramps (assets record which one they use), "
                    f"so the whole frame stays one palette |\n")
    return f"""# {project_name}

{spec['description']}

![preview](preview.png)

Made with `mode8 init --template {template}` on the `{spec['palette']}` palette: the whole frame is one
palette, one light direction (top left), one outline policy and one pixel density ({tw}x{th} tiles, a
{w}x{h} hero). {art_line}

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
| `godot/enemy.gd` | the enemy's patrol: wait, travel, turn round (a slime only moves while it hops) |
| `godot/art/` | engine-ready exports: sprites, `tiles/tiles.tres` (TileSet), props, `shadows/`, `lights/`, UI, font |
| `preview.png` | this scene at 2x, drawn by Mode 8 (what Godot renders) |
{variants}
## Check it

```sh
mode8 verify --godot-project godot --render-scene res://main.tscn --render-frame {CAPTURE_FRAME}
```

renders `main.tscn` headlessly with Godot (software OpenGL under Xvfb) and saves the frame to
`godot/.mode8_render/render.png`; add `--render-golden <png>` to compare it with a frame you saved.
At 1x that frame is `preview.png` halved (a translucent contact shadow may round one level apart).

## Next steps

Run these from this folder:

```sh
mode8 studio .                      # paint or animate any asset
{_export_cmd(template, built)}
{shlex.join(_gen_cmd(template, built))}
```

The `gen` step needs a local ComfyUI (`mode8 doctor` checks it); everything else runs offline.
"""


def _gen_cmd(template: str, built: dict) -> list[str]:
    """``mode8 gen`` that repaints the lead's blockout: the curated master's own prompt and art type (D1)."""
    lead = _lead(template)
    b = built[lead]
    prov = b.get("provenance") or {}
    w, h = b["master"].size
    cmd = ["mode8", "gen", prov.get("prompt") or _TEMPLATE_SPECS[template]["hero_prompt"], "--draft",
           f"assets/{lead}/draft.png", "--size", f"{w}x{h}"]
    if prov.get("art_type") and prov["art_type"] != "sprite":
        cmd += ["--art-type", prov["art_type"]]
    return cmd + ["--out", f"assets/{lead}/gen.png"]


def _export_cmd(template: str, built: dict) -> str:
    """Re-export the lead actor into ``godot/art/<lead>`` (``mode8 export <asset>`` reads the project: frames,
    timing, boxes and the Godot layout)."""
    return shlex.join(["mode8", "export", _lead(template)])


def _next_commands(project: Mode8Project, template: str, built: dict) -> list[str]:
    """Short commands to run from the project root (a leading ``cd`` when it is not the current folder)."""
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
    if built[lead].get("draft") is not None:
        cmds.append(shlex.join(_gen_cmd(template, built)))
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
    built = {a["name"]: _build(a, pals, style, template) for a in _specs(template)}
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


# ---------------------------------------------------------------------------
# Curated starter art (round-2 decision D1)
# ---------------------------------------------------------------------------

STARTER_ART_DIR = Path(__file__).resolve().parent / "starter_art"
STARTER_ART_SCHEMA = "mode8.starter_art/1"
STARTER_ART_ROLES = ("hero", "enemy")
_STARTER_ART_KEYS = {"id", "template", "role", "starter_asset", "archetype", "rig", "art_type", "size", "palette",
                     "prompt", "seed", "candidates", "status"}


def starter_art_manifest() -> dict:
    """The curated-masters manifest (``mode8/starter_art/manifest.json``), validated.

    One entry per template and role (a hero and an enemy for each of the four templates): the
    starter asset it replaces, the archetype and rig of its blockout, the art type, size, palette,
    prompt and seed it is generated with (default flags, at most 4 candidates, one try: decision D3),
    and its ``status`` (``"pending"`` until a reviewed master is stored, then ``"shipped"`` with
    ``master`` / ``draft`` / ``report`` files under ``<id>/``).
    """
    import json

    with open(STARTER_ART_DIR / "manifest.json", encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("schema") != STARTER_ART_SCHEMA:
        raise InputError(f"starter art manifest schema must be {STARTER_ART_SCHEMA!r}", param="starter_art")
    seen = set()
    for e in doc.get("assets") or []:
        missing = _STARTER_ART_KEYS - set(e)
        if missing:
            raise InputError(f"starter art entry {e.get('id')!r} lacks {', '.join(sorted(missing))}", param="starter_art")
        if e["id"] in seen or e["template"] not in TEMPLATES or e["role"] not in STARTER_ART_ROLES:
            raise InputError(f"bad starter art entry {e['id']!r}", param="starter_art")
        if e["status"] not in ("pending", "shipped") or not 1 <= int(e["candidates"]) <= 4:
            raise InputError(f"starter art entry {e['id']!r}: bad status or candidate count", param="starter_art")
        seen.add(e["id"])
    return doc


def _starter_art_entries(template: str) -> list[dict]:
    """The manifest entries of `template` that are shipped (curated masters it uses), in role order."""
    try:
        doc = starter_art_manifest()
    except (OSError, ValueError, InputError):
        return []
    return [e for r in STARTER_ART_ROLES for e in doc["assets"]
            if e["template"] == template and e["role"] == r and e["status"] == "shipped"]


def starter_art_entry(template: str, role: str = "hero") -> dict | None:
    """The manifest entry for `template` and `role` (``hero`` / ``enemy``), or None."""
    _check_template(template)
    return next((e for e in starter_art_manifest()["assets"] if e["template"] == template and e["role"] == role), None)


def starter_art_master(template: str, role: str = "hero", palette=None) -> Image.Image | None:
    """The curated master for `template` / `role` as RGBA, recolored onto `palette` (any palette form)
    when it differs from the entry's own, or None while the entry is still pending."""
    e = starter_art_entry(template, role)
    if e is None or e["status"] != "shipped":
        return None
    path = STARTER_ART_DIR / e["id"] / "master.png"
    if not path.is_file():
        return None
    with Image.open(path) as im:
        master = im.convert("RGBA")
    if palette is None or palette == e["palette"]:
        return master
    from .recolor import apply_color_map, auto_color_map, sprite_colors

    return apply_color_map(master, auto_color_map(sprite_colors([master]), palette))


# ---------------------------------------------------------------------------
# `mode8 init --refresh-godot` (T5-4)
# ---------------------------------------------------------------------------

_SCENE_ROOT_KINDS = {"CharacterBody2D": "character", "StaticBody2D": "static", "AnimatedSprite2D": "sprite",
                     "Node2D": "sprite"}


def _scene_kind_of(tscn: Path) -> str:
    """The `scene_kind` an exported ``<asset>.tscn`` was written with (its root node type)."""
    try:
        text = tscn.read_text(encoding="utf-8")
    except OSError:
        return "auto"
    m = re.search(r'^\[node name="[^"]*" type="([A-Za-z0-9_]+)"\]', text, re.M)
    return _SCENE_ROOT_KINDS.get(m.group(1), "auto") if m else "auto"


def refresh_godot(project_root, assets: list[str] | None = None) -> dict:
    """Re-export a project's art into its Godot folder with the current exporter, keeping the game.

    Every asset that already has an export under ``godot/art/<asset>/`` (an actor or animated fixture:
    ``<asset>.tres`` + ``<asset>.tscn``) is exported again from ``assets/<asset>/`` (frames, recorded
    timing with per-frame ticks, ``boxes.json`` overrides) with the scene kind it had; a static prop at
    ``godot/art/props/<asset>.png`` is rewritten from ``assets/<asset>/master.png``. ``project.godot``,
    ``main.tscn``, ``player.gd``, ``enemy.gd``, tiles, the UI kit and the font are never touched, so edits made in
    Godot survive. `assets` limits the refresh to those names (an unknown name is a ``NotFoundError``).

    Returns ``{"root", "godot", "refreshed": [{"asset", "kind", "files"}], "props": [names], "skipped":
    [names], "files": [paths]}``.
    """
    from .errors import NotFoundError
    from .export import export_project_asset

    root = Path(project_root).resolve()
    godot = root / GODOT_DIR
    if not (godot / "project.godot").is_file():
        raise NotFoundError(f"{root} has no Godot project (godot/project.godot); create one with "
                            "`mode8 init --template <name>`", path=str(godot), param="project_root")
    art = godot / "art"
    asset_root = root / "assets"
    have = sorted(d.name for d in asset_root.iterdir() if d.is_dir()) if asset_root.is_dir() else []
    if assets is not None:
        unknown = [a for a in assets if a not in have]
        if unknown:
            raise NotFoundError(f"unknown asset(s) {', '.join(unknown)}; assets: {', '.join(have) or 'none'}",
                                param="assets")
        names = list(dict.fromkeys(assets))
    else:
        names = have
    out: dict[str, Any] = {"root": str(root), "godot": str(godot), "refreshed": [], "props": [], "skipped": [],
                           "files": []}
    for name in names:
        tscn = art / name / f"{name}.tscn"
        prop = art / "props" / f"{name}.png"
        master = asset_root / name / "master.png"
        if tscn.is_file():
            kind = _scene_kind_of(tscn)
            rep = export_project_asset(root, name, out_dir=str(art / name), formats=["godot", "godot_scene"],
                                       scene_kind=kind)
            out["refreshed"].append({"asset": name, "kind": rep["godot_scene"]["kind"], "files": rep["files"]})
            out["files"] += rep["files"]
        elif prop.is_file() and master.is_file():
            with Image.open(master) as im:
                _fsio.save_image(str(prop), im.convert("RGBA"))
            out["props"].append(name)
            out["files"].append(str(prop))
        else:
            out["skipped"].append(name)
    return out


__all__ = ["FONT_DIR", "GODOT_DIR", "TEMPLATES", "UI_DIR", "build_main_scene", "build_starter", "check_spec",
           "describe_templates", "plan_scene", "refresh_godot", "render_scene", "scaffold_project",
           "starter_art_entry", "starter_art_manifest", "starter_art_master"]
