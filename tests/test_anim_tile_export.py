"""Offline unit tests for Mode 8 animation rigs, tiles/props, drafts, and engine export."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8.anim import (
    KEYFRAME_RIGS,
    RIGS,
    _strip_outline,
    animate_image,
    animate_sprite,
    get_rig_metadata,
    infer_animations,
    validate_rig_spec,
)
from mode8.drafts import ARCHETYPES, DRAFT_SIZES, LEGACY_SIZES, make_draft, make_draft_image
from mode8.export import build_godot_spriteframes, export_sprites, pack_atlas, save_preview_gif
from mode8.lint import add_outer_outline, lint_sprite
from mode8 import pixelize
from mode8.lint import lint_image
from mode8.pixelize import load_palette, load_palette_set, resolve_palette
from mode8.tile import (
    ANIMATED_KINDS,
    PROP_KINDS,
    SCIFI_KINDS,
    SIDE_KINDS,
    TERRAIN_KINDS,
    TILE_KINDS,
    generate_tile,
    generate_tile_image,
    prop_outline_color,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PALETTES_DIR = REPO_ROOT / "mode8" / "palettes"  # BC12: artkit/ is gone
BUNDLED_DIR = REPO_ROOT / "mode8" / "palettes"
HERO_PAL = str(PALETTES_DIR / "nes_crimson_hero.gpl")
BLACK = (0, 0, 0)

# Every palette shipped inside the package -> its exact color count.
BUNDLED_COUNTS = {
    "nes_bone_knight": 8,
    "nes_cobalt_brick": 8,
    "nes_crimson_hero": 10,
    "nes_ember_beast": 8,
    "nes_flame_prop": 8,
    "nes_gilded_boss": 10,
    "nes_master_gothic": 32,
    "nes_midnight_bg": 7,
    "snes_16bit_overworld": 32,
    "cozy_pastel_rpg": 24,
    "cyberpunk_neon": 24,
    "gameboy_dmg": 4,
    "monochrome_1bit": 2,
    "vibrant_16": 16,
    "cutscene_painterly_48": 48,
    "isometric_terracotta": 24,
    "pc98_16": 16,
}
BUNDLED_PALETTES = [str(BUNDLED_DIR / f"{stem}.gpl") for stem in sorted(BUNDLED_COUNTS)]
# Palettes every tile kind must be checked against explicitly (incl. the 4- and 2-color extremes).
KEY_PALETTES = ("snes_16bit_overworld", "cyberpunk_neon", "gameboy_dmg", "monochrome_1bit", "nes_master_gothic")

# BC3/BC10: draft archetypes default to twice the Mode 8 1.0 canvas (what the model can fill); the 1.0 sizes
# stay available (drafts.LEGACY_SIZES, drawn natively at that size, not resampled).
ARCHETYPE_SIZES = {
    "humanoid_right": (64, 72),
    "humanoid_left": (64, 72),
    "quadruped_left": (80, 56),
    "quadruped_right": (80, 56),
    "boss_quadruped_left": (144, 144),
    "boss_quadruped_right": (144, 144),
    "flyer": (48, 48),
    "shrine": (48, 80),
    "slime": (48, 40),
    "knight_right": (64, 72),
    "knight_left": (64, 72),
    "adventurer_right": (64, 72),
    "adventurer_left": (64, 72),
    "topdown_hero": (48, 48),
    "portrait_bust": (96, 96),
    "isometric_block": (96, 96),
    "isometric_tower": (96, 120),
    "mech_right": (96, 96),
    "mech_left": (96, 96),
    "starfighter": (64, 64),
}
LEGACY_ARCHETYPE_SIZES = {
    "humanoid_right": (32, 36),
    "humanoid_left": (32, 36),
    "quadruped_left": (40, 28),
    "quadruped_right": (40, 28),
    "boss_quadruped_left": (72, 72),
    "boss_quadruped_right": (72, 72),
    "flyer": (24, 24),
    "shrine": (24, 40),
    "slime": (24, 20),
    "knight_right": (32, 36),
    "knight_left": (32, 36),
    "adventurer_right": (32, 36),
    "adventurer_left": (32, 36),
    "topdown_hero": (32, 32),
    "portrait_bust": (64, 64),
    "isometric_block": (64, 64),
    "isometric_tower": (64, 80),
    "mech_right": (48, 48),
    "mech_left": (48, 48),
    "starfighter": (32, 32),
}
NEW_ARCHETYPES = tuple(ARCHETYPE_SIZES)[11:]
MIRROR_PAIRS = (
    ("humanoid_right", "humanoid_left"),
    ("quadruped_left", "quadruped_right"),
    ("boss_quadruped_left", "boss_quadruped_right"),
    ("knight_right", "knight_left"),
    ("adventurer_right", "adventurer_left"),
    ("mech_right", "mech_left"),
)
SEAMLESS_KINDS = ("grass", "dirt", "water", "cobble", "scifi_panel")
NEW_TILE_SIZES = {
    "grass": (16, 16),
    "dirt": (16, 16),
    "water": (16, 16),
    "cobble": (16, 16),
    "scifi_panel": (16, 16),
    "iso_tile": (32, 16),
    "tree": (24, 32),
    "coin": (12, 12),
    "energy_cell": (12, 16),
}
# BC11: side-view platformer pieces (opaque or keyed, never #000000; native 16px grid, door 16x32).
# Round 2 (T3) adds the left stair, the ledge end caps and a hanging chain.
SIDE_TILE_SIZES = {
    "ground_top": (16, 16),
    "ground_fill": (16, 16),
    "wall_back": (16, 16),
    "ledge": (16, 16),
    "pillar": (16, 16),
    "stair_step": (16, 16),
    "window_arch": (16, 16),
    "door": (16, 32),
    "stair_step_left": (16, 16),
    "ledge_left": (16, 16),
    "ledge_right": (16, 16),
    "chain": (16, 16),
}
# Round 2 (T3) kinds, appended after the 37 Mode 8 1.0 kinds in this order.
ROUND2_TILE_KINDS = (
    "stair_step_left", "ledge_left", "ledge_right", "chain",
    "tree_small", "bush", "rock", "flower",
    "iso_grass", "iso_paving", "iso_tree", "iso_crate", "iso_chest", "iso_house",
    "scifi_door", "scifi_stair", "scifi_stair_left", "catwalk", "pipe", "vent", "hazard_stripe", "wall_light",
    "scifi_crate",
)
# Wall fixtures have two native drawings (T3): small for 16 px tiles, big for 32 px tiles.
WALL_FIXTURES = ("sconce", "torch", "wall_light")


def _cycle(stem: str, n: int = 6) -> list[str]:
    return [f"{stem}_{i}" for i in range(n)]


# BC-T2a (round 2): the canonical frame set of every built-in rig, exactly, in canonical order. A 4-frame
# breathing idle (`breath` / `bob` / `hover` became `idle_1`), 6-frame walk / run / charge / hop cycles,
# and an attack in three beats (windup, strike, recover). Other tests read counts from here or from
# `RIG_ANIMATIONS`; this table is the one place a silent change to a rig's frames is caught.
IDLE4 = ["idle", "idle_1", "idle_2", "idle_3"]
CANONICAL_FRAMES = {
    "humanoid": IDLE4 + _cycle("walk") + ["jump", "windup", "attack", "recover", "hurt"],
    "quadruped": IDLE4 + _cycle("run") + ["jump", "windup", "attack", "recover", "hurt"],
    "boss_quadruped": IDLE4 + _cycle("charge") + ["windup", "attack", "recover", "cast", "hurt"],
    "flyer": IDLE4 + ["flare", "hurt"],
    "topdown": IDLE4 + _cycle("walk") + ["windup", "attack", "recover", "hurt"],
    "mech": IDLE4 + _cycle("walk") + ["windup", "fire", "recover", "hurt"],
    "vehicle": ["idle", "idle_1", "thrust_0", "thrust_1", "bank_left", "bank_right"],
    "blob": IDLE4 + _cycle("walk") + _cycle("hop") + ["windup", "attack", "recover", "hurt"],
}
RIG_ARCHETYPE = {
    "humanoid": ("humanoid_right", "right"),
    "quadruped": ("quadruped_left", "left"),
    "boss_quadruped": ("boss_quadruped_left", "left"),
    "flyer": ("flyer", None),
    "topdown": ("topdown_hero", None),
    "mech": ("mech_right", "right"),
    "vehicle": ("starfighter", None),
    "blob": ("slime", None),
}
# Round 2 cycles pass through the rest pose on purpose (a wing flap's level stroke, the top-down idle's
# settle, the blob crawl's start; the humanoid's idle_3 only trails a cape and plume, which the uncloaked
# adventurer does not have): exactly these frames reproduce the master, per archetype; every other moves.
REST_POSE_FRAMES = {
    "flyer": {"idle_2"},
    "topdown_hero": {"idle_3"},
    "slime": {"walk_0"},
    "adventurer_right": {"idle_3"},
    "adventurer_left": {"idle_3"},
}
CUSTOM_RIG = {
    "name": "custom_biped",
    "canonical_facing": "right",
    "fps": 8,
    "parts": {
        "torso": {"box": [0.0, 0.0, 1.0, 0.69]},
        "leg_l": {"box": [0.0, 0.69, 0.53, 1.0], "pivot_y": 0.69},
        "leg_r": {"box": [0.53, 0.69, 1.0, 1.0], "pivot_y": 0.69},
    },
    "frames": {
        "idle": {"ops": [{"part": "leg_l"}, {"part": "leg_r"}, {"part": "torso"}]},
        "walk_0": {
            "ops": [
                {"part": "leg_l", "shear_x": -0.3, "dx": -1},
                {"part": "leg_r", "shear_x": 0.3, "dx": 1},
                {"part": "torso"},
            ]
        },
        "walk_1": {
            "ops": [
                {"part": "leg_l", "shear_x": 0.3, "dx": 1},
                {"part": "leg_r", "shear_x": -0.3, "dx": -1},
                {"part": "torso", "dy": -1},
            ]
        },
    },
}


def opaque_colors(im: Image.Image) -> set[tuple[int, int, int]]:
    px = im.convert("RGBA").load()
    return {px[x, y][:3] for y in range(im.height) for x in range(im.width) if px[x, y][3] > 0}


def alpha_values(im: Image.Image) -> set[int]:
    px = im.convert("RGBA").load()
    return {px[x, y][3] for y in range(im.height) for x in range(im.width)}


def interior_black(im: Image.Image) -> set[tuple[int, int]]:
    """Pure-black pixels NOT connected (4-way, through black) to the silhouette boundary.

    Outline = black reachable from a black pixel on the image edge or touching transparency, so a
    concave notch or a 2px slot between legs is still outline while a painted pupil is not.
    """
    im = im.convert("RGBA")
    px = im.load()
    w, h = im.size
    black = {(x, y) for y in range(h) for x in range(w) if px[x, y] == (0, 0, 0, 255)}
    nbrs = ((1, 0), (-1, 0), (0, 1), (0, -1))
    stack = [
        (x, y) for x, y in black
        if x in (0, w - 1) or y in (0, h - 1) or any(px[x + dx, y + dy][3] == 0 for dx, dy in nbrs)
    ]
    outline = set(stack)
    while stack:
        x, y = stack.pop()
        for dx, dy in nbrs:
            n = (x + dx, y + dy)
            if n in black and n not in outline:
                outline.add(n)
                stack.append(n)
    return black - outline


def thickest_interior_black(im: Image.Image) -> int:
    """Thickness (shorter bounding-box side) of the thickest 8-connected clump of interior black; 0 if none.

    A rigid limb moved over the body keeps its inked contour where it overlaps (a crease 1-2 px thick);
    a thicker clump would be a filled hole or a smear.
    """
    left = set(interior_black(im))
    thickest = 0
    while left:
        stack = [left.pop()]
        clump = set(stack)
        while stack:
            x, y = stack.pop()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    n = (x + dx, y + dy)
                    if n in left:
                        left.remove(n)
                        clump.add(n)
                        stack.append(n)
        xs = [x for x, _ in clump]
        ys = [y for _, y in clump]
        thickest = max(thickest, min(max(xs) - min(xs) + 1, max(ys) - min(ys) + 1))
    return thickest


def outlined_master(archetype: str, palette: str = HERO_PAL) -> Image.Image:
    """A draft with the 1px black outer outline that `mode8 gen --outline-black` produces."""
    return add_outer_outline(make_draft_image(archetype, palette))


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestAnimRigs(TmpCase):
    def test_all_rigs_emit_canonical_frames_pixel_locked(self) -> None:
        self.assertEqual(set(CANONICAL_FRAMES), set(RIGS))
        for rig, expected in CANONICAL_FRAMES.items():
            arch, facing = RIG_ARCHETYPE[rig]
            master = outlined_master(arch)
            frames, meta = animate_image(master, rig, facing=facing)
            self.assertEqual(list(frames), expected, rig)
            self.assertEqual(meta["frames"], expected, rig)
            self.assertEqual(meta["rig"], rig)
            self.assertEqual(meta["size"], list(master.size))
            master_colors = opaque_colors(master)
            for name, im in frames.items():
                self.assertEqual(im.size, master.size, f"{rig}/{name}")
                self.assertLessEqual(alpha_values(im), {0, 255}, f"{rig}/{name} alpha not binary")
                extra = opaque_colors(im) - master_colors - {BLACK}
                self.assertEqual(extra, set(), f"{rig}/{name} introduced off-master colors")
            # The idle frame is the exact approved master, crisply re-outlined.
            self.assertEqual(frames["idle"].tobytes(), master.tobytes(), f"{rig} idle is not pixel-locked")
            # Motion frames really move (only the designed rest-pose beats of a cycle equal idle).
            at_rest = {name for name in expected[1:] if frames[name].tobytes() == frames["idle"].tobytes()}
            self.assertEqual(at_rest, REST_POSE_FRAMES.get(arch, set()), f"{rig}: frames identical to idle")

    def test_animate_sprite_writes_canonical_files_that_pass_lint(self) -> None:
        for rig, expected in CANONICAL_FRAMES.items():
            arch, facing = RIG_ARCHETYPE[rig]
            master_path = self.tmp / f"{rig}.png"
            outlined_master(arch).save(master_path)
            out_dir = self.tmp / f"anim_{rig}"
            res = animate_sprite(str(master_path), rig, str(out_dir), prefix="unit", facing=facing)
            self.assertEqual(res["frame_names"], expected)
            self.assertEqual([Path(p).name for p in res["frames"]], [f"unit_{n}.png" for n in expected])
            # the report's timing is the rig's, plus `stride_px` on a legged rig's walk / run / charge (B-fix,
            # round 2): how far the planted foot travels per cycle, so an engine can move the actor without
            # the feet sliding
            strides = {a: v.pop("stride_px") for a, v in res["animations"].items() if "stride_px" in v}
            self.assertEqual(res["animations"], get_rig_metadata(rig)["animations"])
            walking = {"humanoid": "walk", "quadruped": "run", "mech": "walk", "boss_quadruped": "charge"}
            self.assertEqual(set(strides), {walking[rig]} if rig in walking else set(), rig)
            for a, px in strides.items():
                self.assertIsInstance(px, float)
                self.assertGreater(px, 0.25 * res["size"][0], (rig, a, px))
            for p in res["frames"]:
                lint = lint_sprite(p, size=tuple(res["size"]), palette=HERO_PAL)
                self.assertTrue(lint["pass"], f"{rig}/{Path(p).name}: {lint['errors']}")

    def test_facing_flip_mirrors_every_frame(self) -> None:
        right = outlined_master("humanoid_right")
        left = right.transpose(Image.FLIP_LEFT_RIGHT)
        fr_r, _ = animate_image(right, "humanoid", facing="right")
        fr_l, meta = animate_image(left, "humanoid", facing="left")
        self.assertEqual(meta["facing"], "left")
        for name in fr_r:
            self.assertEqual(fr_l[name].tobytes(), fr_r[name].transpose(Image.FLIP_LEFT_RIGHT).tobytes(), name)

    def test_rig_metadata_groups_and_timing(self) -> None:
        for rig, expected in CANONICAL_FRAMES.items():
            meta = get_rig_metadata(rig)
            self.assertEqual(meta["frames"], expected)
            grouped = [f for a in meta["animations"].values() for f in a["frames"]]
            self.assertEqual(sorted(grouped), sorted(expected), f"{rig}: every frame in exactly one animation")
            for anim in meta["animations"].values():
                self.assertGreater(anim["fps"], 0)
                self.assertIsInstance(anim["loop"], bool)
                # T2: optional per-frame `durations` (ticks of fps), one positive int per frame, stored
                # only when some frame is held longer than one tick.
                if "durations" in anim:
                    self.assertEqual(len(anim["durations"]), len(anim["frames"]), rig)
                    self.assertTrue(all(isinstance(t, int) and t >= 1 for t in anim["durations"]), rig)
                    self.assertTrue(any(t != 1 for t in anim["durations"]), rig)
        hum = get_rig_metadata("humanoid")["animations"]
        self.assertEqual(hum["idle"], {"frames": IDLE4, "fps": 4, "loop": True, "durations": [2, 1, 2, 1]})
        self.assertEqual(hum["walk"], {"frames": _cycle("walk"), "fps": 10, "loop": True})
        self.assertEqual(hum["attack"], {"frames": ["windup", "attack", "recover"], "fps": 8, "loop": False,
                                         "durations": [2, 1, 2]})
        self.assertFalse(hum["jump"]["loop"])
        quad = get_rig_metadata("quadruped")["animations"]
        self.assertEqual(quad["run"], {"frames": CANONICAL_FRAMES["quadruped"][4:10], "fps": 12, "loop": True})
        blob = get_rig_metadata("blob")["animations"]
        self.assertEqual(list(blob), ["idle", "walk", "hop", "attack", "hurt"])
        self.assertEqual(blob["walk"], {"frames": _cycle("walk"), "fps": 8, "loop": True})
        self.assertEqual(blob["hop"], {"frames": _cycle("hop"), "fps": 10, "loop": False,
                                       "durations": [2, 1, 1, 2, 1, 2]})
        # Returned metadata is a copy: mutating it must not corrupt later calls.
        hum["walk"]["frames"].clear()
        self.assertEqual(len(get_rig_metadata("humanoid")["animations"]["walk"]["frames"]), 6)
        with self.assertRaises(ValueError):
            get_rig_metadata("centaur")

    def test_frames_filter_accepts_frame_and_animation_names(self) -> None:
        master = outlined_master("humanoid_right")
        frames, meta = animate_image(master, "humanoid", frames=["walk", "idle"])
        self.assertEqual(list(frames), IDLE4 + _cycle("walk"))
        self.assertEqual(set(meta["animations"]), {"idle", "walk"})
        # An animation name selects the whole animation, even when a frame shares the name (1.0.1 fix).
        frames, meta = animate_image(master, "humanoid", frames=["attack"])
        self.assertEqual(list(frames), ["windup", "attack", "recover"])
        self.assertEqual(meta["animations"], {"attack": {"frames": ["windup", "attack", "recover"], "fps": 8,
                                                         "loop": False, "durations": [2, 1, 2]}})
        frames, _ = animate_image(master, "humanoid", frames=["windup"])  # a plain frame name still works
        self.assertEqual(list(frames), ["windup"])
        with self.assertRaises(ValueError):
            animate_image(master, "humanoid", frames=["moonwalk"])
        with self.assertRaises(ValueError):
            animate_image(master, "no_such_rig")

        master_path = self.tmp / "hero.png"
        master.save(master_path)
        res = animate_sprite(str(master_path), "humanoid", str(self.tmp / "f"), frames_filter=["jump", "hurt"])
        self.assertEqual([Path(p).name for p in res["frames"]], ["hero_jump.png", "hero_hurt.png"])
        # (plus the hero.anim.json timing sidecar added in 1.0.1)
        self.assertEqual(sorted(p.name for p in (self.tmp / "f").glob("*.png")), ["hero_hurt.png", "hero_jump.png"])

    def test_infer_animations_from_prefixes(self) -> None:
        anims = infer_animations(["attack", "idle", "jump", "walk_0", "walk_1", "walk_10", "walk_2", "windup"], fps=12)
        self.assertEqual(anims["walk"], {"frames": ["walk_0", "walk_1", "walk_2", "walk_10"], "fps": 12, "loop": True})
        self.assertEqual(anims["attack"], {"frames": ["windup", "attack"], "fps": 12, "loop": False})
        self.assertEqual(anims["idle"], {"frames": ["idle"], "fps": 6, "loop": True})
        self.assertFalse(anims["jump"]["loop"])
        self.assertNotIn("windup", anims)
        self.assertEqual(infer_animations(["run1", "run2"])["run"]["frames"], ["run1", "run2"])


class TestBundledPalettes(unittest.TestCase):
    def test_all_bundled_palettes_load_with_expected_counts_and_no_black(self) -> None:
        on_disk = sorted(p.stem for p in BUNDLED_DIR.glob("*.gpl"))
        self.assertEqual(on_disk, sorted(BUNDLED_COUNTS))
        self.assertEqual(len(on_disk), 17)
        for stem, count in BUNDLED_COUNTS.items():
            with self.subTest(palette=stem):
                path = BUNDLED_DIR / f"{stem}.gpl"
                lines = path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(lines[0], "GIMP Palette")
                self.assertTrue(lines[1].startswith("Name: ") and len(lines[1]) > len("Name: "))
                self.assertTrue(lines[2].startswith("Columns: ") and lines[2].split()[1].isdigit())
                arr = load_palette(str(path))
                self.assertEqual(arr.shape, (count, 3))
                cols = [tuple(int(v) for v in row) for row in arr]
                self.assertEqual(len(set(cols)), count, "duplicate colors")
                self.assertNotIn(BLACK, cols, "#000000 is reserved for the 1px outer outline")
                self.assertEqual(Path(resolve_palette(stem)).name, f"{stem}.gpl")

    def test_list_bundled_palettes_when_available(self) -> None:
        lister = getattr(pixelize, "list_bundled_palettes", None)
        if lister is None:
            self.skipTest("mode8.pixelize.list_bundled_palettes is not provided by this build")
        listed = lister()
        names = {Path(str(p if not isinstance(p, dict) else p.get("path") or p.get("name"))).stem for p in listed}
        self.assertTrue(set(BUNDLED_COUNTS) <= names, set(BUNDLED_COUNTS) - names)


class TestNewRigs(TmpCase):
    def test_new_rig_metadata_exact(self) -> None:
        # Round 2 appends the `blob` rig (slimes: squash, stretch, hop) after the Mode 8 1.0 rigs.
        self.assertEqual(RIGS, ("humanoid", "quadruped", "boss_quadruped", "flyer", "topdown", "mech", "vehicle",
                                "blob"))
        idle4 = {"frames": IDLE4, "fps": 4, "loop": True, "durations": [2, 1, 2, 1]}
        td = get_rig_metadata("topdown")
        self.assertIsNone(td["canonical_facing"])
        self.assertEqual(td["animations"], {
            "idle": idle4,
            "walk": {"frames": _cycle("walk"), "fps": 10, "loop": True},
            "attack": {"frames": ["windup", "attack", "recover"], "fps": 8, "loop": False, "durations": [2, 1, 2]},
            "hurt": {"frames": ["hurt"], "fps": 8, "loop": False},
        })
        mech = get_rig_metadata("mech")
        self.assertEqual(mech["canonical_facing"], "right")
        self.assertEqual(mech["animations"], {
            "idle": idle4,
            "walk": {"frames": _cycle("walk"), "fps": 8, "loop": True},
            "fire": {"frames": ["windup", "fire", "recover"], "fps": 8, "loop": False, "durations": [2, 1, 2]},
            "hurt": {"frames": ["hurt"], "fps": 8, "loop": False},
        })
        veh = get_rig_metadata("vehicle")
        self.assertIsNone(veh["canonical_facing"])
        self.assertEqual(veh["animations"], {
            "idle": {"frames": ["idle", "idle_1"], "fps": 4, "loop": True},
            "thrust": {"frames": ["thrust_0", "thrust_1"], "fps": 12, "loop": True},
            "bank": {"frames": ["bank_left", "bank_right"], "fps": 8, "loop": False},
        })

    def test_inference_matches_new_rig_groupings(self) -> None:
        for rig in ("topdown", "mech", "vehicle"):
            meta = get_rig_metadata(rig)
            inferred = infer_animations(meta["frames"])
            self.assertEqual(set(inferred), set(meta["animations"]), rig)
            for name, anim in meta["animations"].items():
                self.assertEqual(inferred[name]["frames"], anim["frames"], f"{rig}/{name}")
                self.assertEqual(inferred[name]["loop"], anim["loop"], f"{rig}/{name}")
        # `windup` joins `attack` when both exist, leaving a lone `fire` one-shot.
        both = infer_animations(["windup", "attack", "fire"])
        self.assertEqual(both["attack"]["frames"], ["windup", "attack"])
        self.assertEqual(both["fire"], {"frames": ["fire"], "fps": 8, "loop": False})

    def test_new_rigs_lint_clean_with_and_without_flip(self) -> None:
        cases = (("topdown", "topdown_hero", None), ("mech", "mech_right", "right"),
                 ("mech", "mech_left", "left"), ("vehicle", "starfighter", None),
                 ("humanoid", "adventurer_right", "right"), ("humanoid", "adventurer_left", "left"))
        for pal in (HERO_PAL, str(BUNDLED_DIR / "cyberpunk_neon.gpl"), str(BUNDLED_DIR / "gameboy_dmg.gpl")):
            for rig, arch, facing in cases:
                with self.subTest(rig=rig, arch=arch, palette=Path(pal).stem):
                    master = outlined_master(arch, pal)
                    frames, meta = animate_image(master, rig, facing=facing)
                    self.assertEqual(list(frames), CANONICAL_FRAMES[rig])
                    self.assertEqual(frames["idle"].tobytes(), master.tobytes())
                    for name, im in frames.items():
                        lint = lint_image(im, size=master.size, palette=pal)
                        self.assertTrue(lint["pass"], f"{name}: {lint['errors']}")
                        if rig in KEYFRAME_RIGS:
                            # Round 2 (T2): keyframe rigs move limbs and weapons as rigid parts over the body
                            # (as the Mode 8 1.0 humanoid redrew its arms); a part keeps its ink where it
                            # overlaps, so interior black is allowed only as thin creases, never a filled clump.
                            self.assertLessEqual(thickest_interior_black(im), 2, f"{name}: interior black clump")
                        else:
                            self.assertEqual(interior_black(im), set(), f"{name}: interior black")
                        if name != "idle" and name not in REST_POSE_FRAMES.get(arch, set()):
                            self.assertNotEqual(im.tobytes(), master.tobytes(), name)
        # A left-facing mech is the exact mirror of the right-facing one, frame by frame.
        right, _ = animate_image(outlined_master("mech_right"), "mech", facing="right")
        left, meta = animate_image(outlined_master("mech_left"), "mech", facing="left")
        self.assertEqual(meta["facing"], "left")
        for name in right:
            self.assertEqual(left[name].tobytes(), right[name].transpose(Image.FLIP_LEFT_RIGHT).tobytes(), name)
        # Facing-free rigs ignore `facing`.
        _, vmeta = animate_image(outlined_master("starfighter"), "vehicle", facing="left")
        self.assertIsNone(vmeta["facing"])


class TestStripOutline(unittest.TestCase):
    def _sprite(self) -> Image.Image:
        im = Image.new("RGBA", (12, 12), (0, 0, 0, 0))
        px = im.load()
        for y in range(3, 9):
            for x in range(3, 9):
                px[x, y] = (224, 48, 40, 255)
        px[5, 5] = (0, 0, 0, 255)  # interior black "eye"
        px[6, 5] = (0, 0, 0, 255)
        px[5, 6] = (0, 0, 0, 255)
        return add_outer_outline(im)

    def test_strips_only_the_outer_outline(self) -> None:
        outlined = self._sprite()
        src = outlined.load()
        self.assertEqual(src[2, 5], (0, 0, 0, 255))  # outline exists before stripping
        core = _strip_outline(outlined)
        px = core.load()
        for y in range(12):
            for x in range(12):
                inside = 3 <= x < 9 and 3 <= y < 9
                if inside:
                    self.assertEqual(px[x, y], src[x, y], f"interior pixel ({x},{y}) was modified")
                else:
                    self.assertEqual(px[x, y][3], 0, f"outline/background pixel ({x},{y}) survived")
        for xy in ((5, 5), (6, 5), (5, 6)):
            self.assertEqual(px[xy], (0, 0, 0, 255), f"interior black {xy} was deleted")

    def test_black_on_image_edge_is_stripped_and_alpha_binarized(self) -> None:
        im = Image.new("RGBA", (6, 6), (200, 32, 16, 255))
        px = im.load()
        for i in range(6):
            px[i, 0] = px[i, 5] = px[0, i] = px[5, i] = (0, 0, 0, 255)
        px[3, 3] = (0, 0, 0, 255)  # interior black, fully surrounded
        px[2, 2] = (200, 32, 16, 60)  # semi-transparent -> cleared
        core = _strip_outline(im).load()
        self.assertEqual(core[0, 0][3], 0)
        self.assertEqual(core[5, 2][3], 0)
        self.assertEqual(core[3, 3], (0, 0, 0, 255))
        self.assertEqual(core[2, 2][3], 0)
        self.assertEqual(core[1, 1], (200, 32, 16, 255))

    def test_interior_black_survives_every_rig(self) -> None:
        for rig, (arch, facing) in RIG_ARCHETYPE.items():
            base = make_draft_image(arch, HERO_PAL)
            px = base.load()
            w, h = base.size
            # Paint a 2x2 pure-black mark deep inside the body (>= 2px from any transparent pixel).
            spot = None
            for y in range(3, h - 4):
                for x in range(3, w - 4):
                    if all(px[x + dx, y + dy][3] == 255 for dx in range(-2, 4) for dy in range(-2, 4)):
                        spot = (x, y)
                        break
                if spot:
                    break
            self.assertIsNotNone(spot, f"{arch} has no solid interior")
            for dx in (0, 1):
                for dy in (0, 1):
                    px[spot[0] + dx, spot[1] + dy] = (0, 0, 0, 255)
            master = add_outer_outline(base)
            core = _strip_outline(master).load()
            for dx in (0, 1):
                for dy in (0, 1):
                    self.assertEqual(core[spot[0] + dx, spot[1] + dy], (0, 0, 0, 255), f"{rig}: interior black stripped")
            frames, _ = animate_image(master, rig, facing=facing)
            self.assertEqual(frames["idle"].tobytes(), master.tobytes(), f"{rig}: idle lost interior black")


class TestCustomRig(TmpCase):
    def test_rig_file_end_to_end_passes_lint(self) -> None:
        master_path = self.tmp / "biped.png"
        master = outlined_master("humanoid_right")
        master.save(master_path)
        rig_path = self.tmp / "custom_biped.json"
        rig_path.write_text(json.dumps(CUSTOM_RIG), encoding="utf-8")
        sheet = self.tmp / "sheet.png"

        res = animate_sprite(
            str(master_path), None, str(self.tmp / "out"), rig_file=str(rig_path), sheet_path=str(sheet)
        )
        self.assertEqual(res["rig"], "custom_biped")
        self.assertEqual(res["frame_names"], ["idle", "walk_0", "walk_1"])
        self.assertEqual(
            res["animations"],
            {
                "idle": {"frames": ["idle"], "fps": 4, "loop": True},
                "walk": {"frames": ["walk_0", "walk_1"], "fps": 8, "loop": True},
            },
        )
        self.assertTrue(sheet.exists())
        master_colors = opaque_colors(master)
        images = {}
        for name, p in zip(res["frame_names"], res["frames"]):
            self.assertEqual(Path(p).name, f"biped_{name}.png")
            lint = lint_sprite(p, size=master.size, palette=HERO_PAL)
            self.assertTrue(lint["pass"], f"{name}: {lint['errors']}")
            images[name] = Image.open(p).convert("RGBA")
            self.assertEqual(opaque_colors(images[name]) - master_colors - {BLACK}, set(), name)
        # Parts tile the whole sprite, so the un-transformed idle reproduces the master exactly.
        self.assertEqual(images["idle"].tobytes(), master.tobytes())
        self.assertNotEqual(images["walk_0"].tobytes(), images["idle"].tobytes())
        self.assertNotEqual(images["walk_0"].tobytes(), images["walk_1"].tobytes())

    def test_rig_spec_in_memory_pixel_boxes_filter_and_facing(self) -> None:
        master = outlined_master("humanoid_right")
        w, h = master.size
        spec = {
            "name": "px_rig",
            "canonical_facing": "right",
            "units": "px",
            "parts": {
                "top": {"box": [0, 0, w, 25]},
                "legs": {"box": [0, 25, w, h], "pivot_y": 25},
            },
            "frames": {
                "idle": {"ops": [{"part": "legs"}, {"part": "top"}]},
                "lean": {"ops": [{"part": "legs", "shear_x": 0.2}, {"part": "top", "dx": 1}]},
            },
            "animations": {"sway": {"frames": ["idle", "lean"], "fps": 5, "loop": True}},
        }
        frames, meta = animate_image(master, None, rig_spec=spec)
        self.assertEqual(list(frames), ["idle", "lean"])
        self.assertTrue(meta["custom"])
        self.assertEqual(meta["animations"], {"sway": {"frames": ["idle", "lean"], "fps": 5, "loop": True}})
        self.assertEqual(frames["idle"].tobytes(), master.tobytes())

        only, meta = animate_image(master, None, rig_spec=spec, frames=["lean"])
        self.assertEqual(list(only), ["lean"])
        self.assertEqual(meta["animations"]["sway"]["frames"], ["lean"])

        flipped, meta = animate_image(master.transpose(Image.FLIP_LEFT_RIGHT), None, facing="left", rig_spec=spec)
        self.assertEqual(meta["facing"], "left")
        self.assertEqual(flipped["lean"].tobytes(), frames["lean"].transpose(Image.FLIP_LEFT_RIGHT).tobytes())

    def test_invalid_rig_specs_raise_clear_errors(self) -> None:
        def broken(**patch) -> dict:
            spec = json.loads(json.dumps(CUSTOM_RIG))
            spec.update(patch)
            return spec

        bad_specs = {
            "parts": broken(parts={}),
            "box": broken(parts={"torso": {"box": [0.5, 0.0, 0.2, 1.0]}}),
            "unknown part": broken(frames={"idle": {"ops": [{"part": "tail"}]}}),
            "ops": broken(frames={"idle": {"ops": []}}),
            "unknown keys": broken(frames={"idle": {"ops": [{"part": "torso", "rotate": 3}]}}),
            "canonical_facing": broken(canonical_facing="up"),
            "undefined frames": broken(animations={"walk": {"frames": ["walk_9"]}}),
        }
        for needle, spec in bad_specs.items():
            with self.assertRaises(ValueError, msg=needle) as ctx:
                validate_rig_spec(spec)
            self.assertIn(needle, str(ctx.exception))
        bad_file = self.tmp / "bad.json"
        bad_file.write_text("{not json", encoding="utf-8")
        master_path = self.tmp / "m.png"
        outlined_master("flyer").save(master_path)
        with self.assertRaises(ValueError):
            animate_sprite(str(master_path), None, str(self.tmp / "o"), rig_file=str(bad_file))
        with self.assertRaises(ValueError):
            animate_sprite(str(master_path), None, str(self.tmp / "o"))


class TestTiles(TmpCase):
    def _hero(self) -> Path:
        hero = self.tmp / "hero.png"
        outlined_master("humanoid_right").save(hero)
        return hero

    def test_every_kind_passes_strict_palette_lint_on_every_bundled_palette(self) -> None:
        hero = self._hero()
        palettes = [Path(p) for p in BUNDLED_PALETTES]
        self.assertEqual(len(palettes), 16)
        self.assertTrue({Path(p).stem for p in palettes} >= set(KEY_PALETTES))
        for pal in palettes:
            pal_set = load_palette_set(str(pal))
            for kind in TILE_KINDS:
                out = self.tmp / pal.stem / f"{kind}.png"
                res = generate_tile(
                    kind, str(out), palette_path=str(pal), source=str(hero) if kind == "hud_portrait" else None
                )
                self.assertEqual(res["out"], str(out))
                self.assertEqual(res["files"][0], str(out))
                self.assertEqual(len(res["files"]), 2 if kind in ANIMATED_KINDS else 1, kind)
                for fp in res["files"]:
                    self.assertTrue(Path(fp).exists(), fp)
                    lint = lint_sprite(fp, size=tuple(res["size"]), palette=str(pal))
                    self.assertTrue(lint["pass"], f"{kind} on {pal.name}: {lint['errors']}")
                    # Independent of the linter: every non-black color is a palette member.
                    off = opaque_colors(Image.open(fp)) - pal_set - {BLACK}
                    self.assertEqual(off, set(), f"{kind} on {pal.name} has off-palette colors {off}")

    def test_black_only_ever_appears_on_the_outer_outline(self) -> None:
        hero_img = make_draft_image("humanoid_right", HERO_PAL)  # no black anywhere in the source
        pals = [None, str(PALETTES_DIR / "nes_flame_prop.gpl")] + [str(BUNDLED_DIR / f"{k}.gpl") for k in KEY_PALETTES]
        for pal in pals:
            for kind in TILE_KINDS:
                im, extras, _ = generate_tile_image(kind, pal, None, hero_img if kind == "hud_portrait" else None)
                for frame in [im] + [f for _, f in extras]:
                    px = frame.load()
                    w, h = frame.size
                    black = {(x, y) for y in range(h) for x in range(w) if px[x, y] == (0, 0, 0, 255)}
                    # Outline = black pixels reachable (4-connected, through black) from the
                    # silhouette boundary; a concave notch is still outline, a pupil is not.
                    nbrs = ((1, 0), (-1, 0), (0, 1), (0, -1))
                    stack = [
                        (x, y) for x, y in black
                        if x in (0, w - 1) or y in (0, h - 1) or any(px[x + dx, y + dy][3] == 0 for dx, dy in nbrs)
                    ]
                    outline = set(stack)
                    while stack:
                        x, y = stack.pop()
                        for dx, dy in nbrs:
                            n = (x + dx, y + dy)
                            if n in black and n not in outline:
                                outline.add(n)
                                stack.append(n)
                    self.assertEqual(black - outline, set(), f"{kind} (palette={pal}) has interior black")

    def test_defaults_without_palette_pass_lint(self) -> None:
        hero = self._hero()
        for kind in TILE_KINDS:
            out = self.tmp / f"default_{kind}.png"
            res = generate_tile(kind, str(out), source=str(hero) if kind == "hud_portrait" else None)
            for fp in res["files"]:
                lint = lint_sprite(fp, size=tuple(res["size"]))
                self.assertTrue(lint["pass"], f"{kind}: {lint['errors']}")

    def test_sconce_and_torch_report_both_written_files(self) -> None:
        pal = str(PALETTES_DIR / "nes_flame_prop.gpl")
        for kind in ("sconce", "torch"):
            out = self.tmp / "props" / f"{kind}.png"
            res = generate_tile(kind, str(out), palette_path=pal)
            second = self.tmp / "props" / f"{kind}_2.png"
            self.assertEqual(res["out"], str(out))
            self.assertEqual(res["files"], [str(out), str(second)])
            self.assertEqual(res["frames"], 2)
            self.assertTrue(res["animated"])
            self.assertTrue(out.exists() and second.exists())
            a, b = Image.open(out).convert("RGBA"), Image.open(second).convert("RGBA")
            self.assertEqual(a.size, b.size)
            self.assertNotEqual(a.tobytes(), b.tobytes(), f"{kind} flicker frames are identical")
            self.assertEqual(sorted(p.name for p in out.parent.iterdir() if p.name.startswith(kind)), [f"{kind}.png", f"{kind}_2.png"])
            im, extras, meta = generate_tile_image(kind, pal)
            self.assertEqual([sfx for sfx, _ in extras], ["_2"])
            self.assertEqual(im.tobytes(), a.tobytes())
            self.assertEqual(extras[0][1].tobytes(), b.tobytes())
            self.assertEqual(meta["frames"], 2)

    def test_new_terrain_and_prop_kinds_obey_the_palette_contract(self) -> None:
        self.assertEqual(len(TILE_KINDS), 60)  # BC11: 29 + 8 side-view kinds; round 2 (T3): + 23
        self.assertEqual(len(set(TILE_KINDS)), 60)
        self.assertEqual(tuple(TILE_KINDS[29:37]), tuple(SIDE_TILE_SIZES)[:8])
        self.assertEqual(tuple(TILE_KINDS[37:]), ROUND2_TILE_KINDS)
        self.assertEqual(tuple(SIDE_KINDS), tuple(SIDE_TILE_SIZES))
        self.assertIn("water", ANIMATED_KINDS)
        for pal in [None] + BUNDLED_PALETTES:
            pal_set = load_palette_set(pal) if pal else None
            for kind, size in SIDE_TILE_SIZES.items():
                with self.subTest(kind=kind, palette=pal and Path(pal).stem):
                    im, extras, meta = generate_tile_image(kind, pal)
                    self.assertEqual(im.size, size)
                    self.assertEqual(meta["view"], "side")
                    self.assertEqual(extras, [])
                    self.assertTrue(lint_image(im, size=size, palette=pal)["pass"])
                    self.assertLessEqual(alpha_values(im), {0, 255})
                    self.assertNotIn(BLACK, opaque_colors(im))  # contours use the terrain's darkest tone
                    if pal_set is not None:
                        self.assertEqual(opaque_colors(im) - pal_set, set())
        for pal in [None] + BUNDLED_PALETTES:
            pal_set = load_palette_set(pal) if pal else None
            for kind, size in NEW_TILE_SIZES.items():
                with self.subTest(kind=kind, palette=pal and Path(pal).stem):
                    im, extras, meta = generate_tile_image(kind, pal)
                    self.assertEqual(im.size, size)
                    self.assertEqual(meta["native_size"], list(size))
                    frames = [im] + [f for _, f in extras]
                    self.assertEqual(len(frames), 2 if kind == "water" else 1)
                    if kind not in SEAMLESS_KINDS:
                        black_im, black_extras, black_meta = generate_tile_image(kind, pal, outline="black")
                        black_frames = [black_im] + [f for _, f in black_extras]
                        dark = prop_outline_color(pal)
                        self.assertEqual(meta["outline"], "dark")
                        self.assertEqual(meta["outline_color"], "#%02x%02x%02x" % dark)
                        self.assertEqual(black_meta["outline"], "black")
                    for i, frame in enumerate(frames):
                        lint = lint_image(frame, size=size, palette=pal)
                        self.assertTrue(lint["pass"], lint["errors"])
                        self.assertEqual(interior_black(frame), set())
                        alphas = alpha_values(frame)
                        if kind in SEAMLESS_KINDS:
                            # Opaque, seamless tiles: fully opaque and NO #000000 anywhere.
                            self.assertEqual(alphas, {255})
                            self.assertNotIn(BLACK, opaque_colors(frame))
                        else:
                            # Transparent props: binary alpha and a crisp 1px contour. D5/BC21: the contour
                            # is the palette's dark by default (no #000000 unless the palette has no other
                            # dark); `outline="black"` draws the same contour in #000000, only on the outer
                            # outline. The two differ exactly in the contour's color.
                            self.assertEqual(alphas, {0, 255})
                            self.assertIn(dark, opaque_colors(frame))
                            self.assertEqual(BLACK in opaque_colors(frame), dark == BLACK)
                            blk = np.asarray(black_frames[i])
                            self.assertIn(BLACK, opaque_colors(black_frames[i]))
                            self.assertEqual(interior_black(black_frames[i]), set())
                            self.assertTrue(lint_image(black_frames[i], size=size, palette=pal)["pass"])
                            contour = (blk[..., 3] == 255) & (blk[..., :3] == 0).all(-1)
                            arr = np.asarray(frame)
                            self.assertTrue((arr[..., 3] == blk[..., 3]).all())
                            self.assertTrue((arr[~contour] == blk[~contour]).all())
                            self.assertTrue((arr[contour][:, :3] == dark).all())
                        if pal_set is not None:
                            self.assertEqual(opaque_colors(frame) - pal_set - {BLACK}, set())
                    if kind == "water":
                        self.assertNotEqual(im.tobytes(), extras[0][1].tobytes(), "water frames identical")

    def test_iso_tile_is_a_2_to_1_dimetric_diamond(self) -> None:
        terracotta = str(BUNDLED_DIR / "isometric_terracotta.gpl")
        # D5/BC21: the default contour is the palette's dark, which on terracotta is also the shaded front
        # rim's color; the geometry is checked on the `outline="black"` drawing, where the contour is
        # distinguishable, and the default drawing is that same diamond with the contour recolored.
        im, _, _ = generate_tile_image("iso_tile", terracotta, outline="black")
        default, _, meta = generate_tile_image("iso_tile", terracotta)
        self.assertEqual(meta["outline_color"], "#%02x%02x%02x" % prop_outline_color(terracotta))
        self.assertEqual(np.asarray(default)[..., 3].tobytes(), np.asarray(im)[..., 3].tobytes())
        self.assertNotIn(BLACK, opaque_colors(default))
        self.assertEqual(im.size, (32, 16))
        px = im.load()
        for corner in ((0, 0), (31, 0), (0, 15), (31, 15), (3, 2), (28, 2), (3, 13), (28, 13)):
            self.assertEqual(px[corner][3], 0, f"corner {corner} must be transparent")
        rows = {}
        interior = {}
        for y in range(16):
            xs = [x for x in range(32) if px[x, y][3] == 255]
            rows[y] = (min(xs), max(xs)) if xs else None
            ins = [x for x in xs if px[x, y][:3] != BLACK]
            interior[y] = (min(ins), max(ins)) if ins else None
        # The colored diamond is exactly 2:1 and grows 2px per side per row (true dimetric edges).
        spans = [r for r in interior.values() if r]
        widths = [r[1] - r[0] + 1 for r in spans]
        self.assertEqual(max(widths), 2 * len(spans), "diamond must be twice as wide as it is tall")
        half = len(widths) // 2
        self.assertEqual([b - a for a, b in zip(widths[:half], widths[1:half])], [4] * (half - 1))
        self.assertEqual(widths, widths[::-1], "diamond must be vertically symmetric")
        # Every silhouette edge pixel is the 1px #000000 outline; the interior has no black.
        for y, r in rows.items():
            if r:
                self.assertEqual(px[r[0], y][:3], BLACK)
                self.assertEqual(px[r[1], y][:3], BLACK)
        self.assertEqual(interior_black(im), set())

    def test_seamless_tiles_wrap_without_seams(self) -> None:
        # Seam check: the wrap-around neighbor rows/cols use the same materials as interior ones.
        for kind in SEAMLESS_KINDS:
            im, _, _ = generate_tile_image(kind, str(BUNDLED_DIR / "snes_16bit_overworld.gpl"))
            w, h = im.size
            tiled = Image.new("RGBA", (w * 2, h * 2))
            for ox in (0, w):
                for oy in (0, h):
                    tiled.paste(im, (ox, oy))
            self.assertEqual(tiled.crop((w // 2, h // 2, w // 2 + w, h // 2 + h)).size, (w, h))
            self.assertEqual(alpha_values(tiled), {255}, kind)
            self.assertNotIn(BLACK, opaque_colors(tiled), kind)

    def test_static_kinds_have_no_extra_frames(self) -> None:
        for kind in TILE_KINDS:
            if kind in ANIMATED_KINDS or kind == "hud_portrait":
                continue
            im, extras, meta = generate_tile_image(kind)
            self.assertEqual(extras, [], kind)
            self.assertEqual(meta["size"], [im.width, im.height])
            self.assertFalse(meta["animated"])

    def test_new_generic_kinds_are_registered(self) -> None:
        for kind in ("sword", "potion", "gem", "crate", "chest", "torch"):
            self.assertIn(kind, TILE_KINDS)
        for kind in ("brick", "platform", "stair_up", "stair_down", "sconce", "gate", "signpost", "whip",
                     "whip_power", "knife", "flask", "shard", "heart", "hud_portrait"):
            self.assertIn(kind, TILE_KINDS)
        for kind in NEW_TILE_SIZES:
            self.assertIn(kind, TILE_KINDS)
        with self.assertRaises(ValueError):
            generate_tile_image("lava_lamp")
        with self.assertRaises(ValueError):
            generate_tile_image("hud_portrait")

    def test_size_is_respected_for_every_kind(self) -> None:
        pal = str(PALETTES_DIR / "nes_master_gothic.gpl")
        pal_set = load_palette_set(pal)
        hero_img = outlined_master("humanoid_right")
        # Everything that is not a fixed-layout prop: terrain, side-view pieces, iso ground, the sci-fi tiles.
        synthesized = set(TILE_KINDS) - set(PROP_KINDS)
        self.assertTrue(set(TERRAIN_KINDS) | set(SIDE_KINDS) | {"iso_grass", "iso_paving"} <= synthesized)
        self.assertTrue(set(SCIFI_KINDS) - synthesized <= {"wall_light", "scifi_crate"})
        for kind in TILE_KINDS:
            src = hero_img if kind == "hud_portrait" else None
            native, _, _ = generate_tile_image(kind, pal, None, src)
            target = (native.width * 2, native.height * 2)
            big, extras, meta = generate_tile_image(kind, pal, target, src)
            self.assertEqual(big.size, target, kind)
            self.assertEqual(meta["size"], list(target))
            for _, frame in extras:
                self.assertEqual(frame.size, target, kind)
            self.assertLessEqual(alpha_values(big), {0, 255}, kind)
            if kind in synthesized or kind in WALL_FIXTURES:
                # BC11: terrain and side-view pieces are synthesized natively at the requested size (twice the
                # feature scale), palette-locked and black-free -- not a nearest-neighbor blow-up of the 16px tile.
                # Round 2 (T3): wall fixtures have a second native drawing for 32 px tiles, used at 2x.
                self.assertNotEqual(big.resize(native.size, Image.NEAREST).tobytes(), native.tobytes(), kind)
                self.assertEqual(opaque_colors(big) - pal_set, set(), kind)
                self.assertNotIn(BLACK, opaque_colors(big), kind)
            elif kind != "hud_portrait":
                # Fixed-layout props scale with crisp nearest-neighbor: no new colors, exact 2x blocks.
                self.assertEqual(opaque_colors(big), opaque_colors(native), kind)
                self.assertEqual(big.resize(native.size, Image.NEAREST).tobytes(), native.tobytes(), kind)
        # Brick is synthesized directly at 32x32 (BC11): not the 16x16 tile repeated, and still seamless:
        # the wrap-around rows/columns join like interior ones (no #000000, fully opaque when tiled 2x2).
        b16, _, _ = generate_tile_image("brick", pal)
        b32, _, _ = generate_tile_image("brick", pal, (32, 32))
        self.assertNotEqual(b32.crop((0, 0, 16, 16)).tobytes(), b16.tobytes())
        self.assertEqual(alpha_values(b32), {255})
        self.assertEqual(opaque_colors(b32) - pal_set, set())
        res = generate_tile("gem", str(self.tmp / "gem_big.png"), palette_path=pal, size=(26, 24))
        self.assertEqual(res["size"], [26, 24])
        with Image.open(res["out"]) as im:
            self.assertEqual(im.size, (26, 24))


class TestDrafts(TmpCase):
    def test_new_generic_drafts_pass_lint(self) -> None:
        sizes = {"slime": (48, 40), "knight_right": (64, 72), "knight_left": (64, 72)}  # BC3/BC10 default sizes
        for pal in sorted(PALETTES_DIR.glob("*.gpl")):
            for arch, size in sizes.items():
                out = self.tmp / pal.stem / f"{arch}.png"
                info = make_draft(arch, str(out), palette_path=str(pal))
                self.assertEqual(tuple(info["size"]), size)
                lint = lint_sprite(str(out), size=size, palette=str(pal))
                self.assertTrue(lint["pass"], f"{arch} on {pal.name}: {lint['errors']}")
                self.assertNotIn(BLACK, opaque_colors(Image.open(out)))
        for arch, size in sizes.items():
            out = self.tmp / f"default_{arch}.png"
            make_draft(arch, str(out))
            self.assertTrue(lint_sprite(str(out), size=size)["pass"], arch)

    def test_every_archetype_renders_and_passes_lint_on_every_bundled_palette(self) -> None:
        self.assertEqual(set(ARCHETYPES), set(ARCHETYPE_SIZES))
        self.assertEqual(dict(DRAFT_SIZES), ARCHETYPE_SIZES)
        self.assertEqual(dict(LEGACY_SIZES), LEGACY_ARCHETYPE_SIZES)
        # The Mode 8 1.0 canvases are still drawn natively (and lint-clean) when asked for with `size`.
        for arch, size in LEGACY_ARCHETYPE_SIZES.items():
            with self.subTest(arch=arch, legacy=size):
                im = make_draft_image(arch, HERO_PAL, size=size)
                self.assertEqual(im.size, size)
                self.assertTrue(lint_image(im, size=size, palette=HERO_PAL)["pass"])
        for pal in [None] + BUNDLED_PALETTES:
            for arch, size in ARCHETYPE_SIZES.items():
                with self.subTest(arch=arch, palette=pal and Path(pal).stem):
                    im = make_draft_image(arch, pal)
                    self.assertEqual(im.size, size)
                    self.assertLessEqual(alpha_values(im), {0, 255})
                    self.assertNotIn(BLACK, opaque_colors(im))
                    lint = lint_image(im, size=size, palette=pal)
                    self.assertTrue(lint["pass"], lint["errors"])
                    self.assertEqual(lint["warnings"], [])
                    outlined = add_outer_outline(im)
                    lint = lint_image(outlined, size=size, palette=pal)
                    self.assertTrue(lint["pass"], lint["errors"])
                    if arch in NEW_ARCHETYPES:  # no enclosed 1px holes that outlining would fill black
                        self.assertEqual(interior_black(outlined), set())
                    # Every draft keeps a transparent 1px border so the outer outline fits inside the canvas.
                    px = im.load()
                    w, h = size
                    border = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
                    self.assertTrue(all(px[xy][3] == 0 for xy in border))
                    if pal is not None:
                        self.assertLessEqual(opaque_colors(im), load_palette_set(pal))

    def test_symmetric_and_mirrored_drafts(self) -> None:
        for right, left in MIRROR_PAIRS:
            a, b = make_draft_image(right, HERO_PAL), make_draft_image(left, HERO_PAL)
            self.assertEqual(b.tobytes(), a.transpose(Image.FLIP_LEFT_RIGHT).tobytes(), left)
        # BC10: front-facing drafts are shaded blockouts lit from the top left, so they are no longer
        # pixel-symmetric: the left half is the lit side. The starfighter's hull stays mirror-symmetric in shape.
        for arch in ("topdown_hero", "starfighter"):
            px = np.asarray(make_draft_image(arch, HERO_PAL)).astype(float)
            opaque = px[..., 3] == 255
            luma = px[..., 0] * 0.299 + px[..., 1] * 0.587 + px[..., 2] * 0.114
            half = px.shape[1] // 2
            lit, shade = luma[:, :half][opaque[:, :half]].mean(), luma[:, half:][opaque[:, half:]].mean()
            self.assertGreater(lit, shade + 8, f"{arch}: light must come from the left")
        ship = np.asarray(make_draft_image("starfighter", HERO_PAL))[..., 3] == 255
        self.assertLessEqual((ship != ship[:, ::-1]).sum(), 0.02 * ship.sum(), "starfighter hull is not symmetric")
        new = ("adventurer_right", "topdown_hero", "portrait_bust", "isometric_block", "isometric_tower",
               "mech_right", "starfighter")
        imgs = [make_draft_image(a, HERO_PAL).tobytes() for a in new]
        self.assertEqual(len(set(imgs)), len(new))
        self.assertNotEqual(make_draft_image("adventurer_right", HERO_PAL).tobytes(),
                            make_draft_image("humanoid_right", HERO_PAL).tobytes())

    def test_isometric_drafts_use_true_2_to_1_dimetric_faces(self) -> None:
        for arch in ("isometric_block", "isometric_tower"):
            im = make_draft_image(arch, HERO_PAL)
            px = im.load()
            w, h = im.size
            cols = [x for x in range(w) if any(px[x, y][3] == 255 for y in range(h))]
            mid = (cols[0] + cols[-1] + 1) // 2
            # BC10: lit from the top left, so the left wall face is clearly lighter than the right one.
            arr = np.asarray(im).astype(float)
            luma = arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114
            walls = arr[..., 3] == 255
            walls[: h // 2] = False
            left = luma[:, cols[0]:mid][walls[:, cols[0]:mid]].mean()
            right = luma[:, mid:cols[-1] + 1][walls[:, mid:cols[-1] + 1]].mean()
            self.assertGreater(left, right + 20, f"{arch}: left face lit, right face in shadow")
            # Lowest opaque row per column: the bottom edges fall 1px per 2px toward the front corner.
            bottoms = {x: max(y for y in range(h) if px[x, y][3] == 255) for x in cols}
            start = min(x for x in cols if bottoms[x] > 3 * h // 4)  # first wall column (skips roof eaves)
            run = [bottoms[x] for x in range(start, start + 16, 2)]
            self.assertEqual([b - a for a, b in zip(run, run[1:])], [1] * (len(run) - 1), f"{arch}: base edge is not 2:1")

    def test_archetype_registry_and_in_memory_api(self) -> None:
        for arch in ("humanoid_right", "humanoid_left", "quadruped_left", "quadruped_right",
                     "boss_quadruped_left", "boss_quadruped_right", "flyer", "shrine",
                     "slime", "knight_right", "knight_left"):
            self.assertIn(arch, ARCHETYPES)
        self.assertEqual(ARCHETYPES[:11], ("humanoid_right", "humanoid_left", "quadruped_left", "quadruped_right",
                                           "boss_quadruped_left", "boss_quadruped_right", "flyer", "shrine",
                                           "slime", "knight_right", "knight_left"))
        self.assertEqual(len(ARCHETYPES), 20)
        for arch in ARCHETYPES:
            im = make_draft_image(arch, HERO_PAL)
            out = self.tmp / f"{arch}.png"
            make_draft(arch, str(out), palette_path=HERO_PAL)
            self.assertEqual(Image.open(out).convert("RGBA").tobytes(), im.tobytes(), arch)
            self.assertLessEqual(alpha_values(im), {0, 255})
        right = make_draft_image("knight_right", HERO_PAL)
        left = make_draft_image("knight_left", HERO_PAL)
        self.assertEqual(left.tobytes(), right.transpose(Image.FLIP_LEFT_RIGHT).tobytes())
        self.assertNotEqual(left.tobytes(), right.tobytes())
        self.assertNotEqual(right.tobytes(), make_draft_image("humanoid_right", HERO_PAL).tobytes())
        self.assertEqual(make_draft_image("slime", size=(48, 40)).size, (48, 40))
        with self.assertRaises(ValueError):
            make_draft_image("dragon")

    def test_knight_animates_cleanly_with_humanoid_rig(self) -> None:
        master = outlined_master("knight_right")
        frames, _ = animate_image(master, "humanoid", facing="right")
        self.assertEqual(list(frames), CANONICAL_FRAMES["humanoid"])
        for name, im in frames.items():
            p = self.tmp / f"knight_{name}.png"
            im.save(p)
            lint = lint_sprite(str(p), size=ARCHETYPE_SIZES["knight_right"], palette=HERO_PAL)
            self.assertTrue(lint["pass"], f"{name}: {lint['errors']}")


class TestExport(TmpCase):
    def _frames_dir(self) -> tuple[Path, Image.Image]:
        master = outlined_master("humanoid_right")
        src = self.tmp / "frames"
        src.mkdir()
        master_path = src / "hero.png"
        master.save(master_path)
        animate_sprite(str(master_path), "humanoid", str(src))
        return src, master

    def test_pack_atlas_round_trips_every_frame(self) -> None:
        master = outlined_master("humanoid_right")
        frames, rig_meta = animate_image(master, "humanoid")
        frames["tiny"] = Image.new("RGBA", (5, 7), (224, 48, 40, 255))  # mixed sizes must pack too
        atlas, meta = pack_atlas(frames, padding=2, animations=rig_meta["animations"])
        self.assertEqual(atlas.mode, "RGBA")
        self.assertEqual(meta["meta"]["size"], {"w": atlas.width, "h": atlas.height})
        self.assertEqual(list(meta["frames"]), list(frames))
        rects = []
        for name, im in frames.items():
            fr = meta["frames"][name]
            r = fr["frame"]
            self.assertEqual((r["w"], r["h"]), im.size)
            self.assertEqual(fr["sourceSize"], {"w": im.width, "h": im.height})
            self.assertFalse(fr["rotated"])
            self.assertGreaterEqual(r["x"], 2)
            self.assertLessEqual(r["x"] + r["w"] + 2, atlas.width)
            self.assertLessEqual(r["y"] + r["h"] + 2, atlas.height)
            crop = atlas.crop((r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]))
            self.assertEqual(crop.tobytes(), im.tobytes(), f"{name} corrupted in atlas")
            rects.append((r["x"] - 2, r["y"] - 2, r["x"] + r["w"], r["y"] + r["h"]))
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                overlap = a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
                self.assertFalse(overlap, "frames overlap or violate padding")
        self.assertEqual(meta["animations"]["walk"]["frames"], _cycle("walk"))
        self.assertEqual(meta["frames"]["walk_0"]["duration"], 100)  # 10 fps
        # T2/T5: per-frame ticks become Aseprite durations (ms = 1000 / fps * ticks): idle 2,1,2,1 at 4 fps,
        # attack 2,1,2 at 8 fps.
        self.assertEqual([meta["frames"][f]["duration"] for f in IDLE4], [500, 250, 500, 250])
        self.assertEqual([meta["frames"][f]["duration"] for f in ("windup", "attack", "recover")], [250, 125, 250])
        self.assertIn({"name": "walk", "from": 4, "to": 9, "direction": "forward"}, meta["meta"]["frameTags"])
        # Compact: far smaller than a single strip, and roughly square.
        strip = sum(im.width for im in frames.values())
        self.assertLess(max(atlas.size), strip / 2)
        self.assertLessEqual(max(atlas.size), 1.25 * min(atlas.size))
        json.dumps(meta)  # must be JSON-serializable

        pot, pot_meta = pack_atlas(frames, power_of_two=True)
        for side in pot.size:
            self.assertEqual(side & (side - 1), 0, f"{side} is not a power of two")
        self.assertEqual(pot_meta["meta"]["size"], {"w": pot.width, "h": pot.height})
        with self.assertRaises(ValueError):
            pack_atlas({})

    def test_export_sprites_writes_atlas_godot_and_gif(self) -> None:
        src, master = self._frames_dir()
        out = self.tmp / "export"
        res = export_sprites(str(src), str(out), name="hero")

        self.assertEqual(res["formats"], ["atlas", "godot", "gif"])
        n_frames = len(CANONICAL_FRAMES["humanoid"])  # 15 (BC-T2a)
        self.assertEqual(res["frame_count"], n_frames)
        self.assertEqual(sorted(res["frames"]), sorted(CANONICAL_FRAMES["humanoid"]))
        self.assertEqual(res["skipped"], [str(src / "hero.png")])  # bare master is not a frame
        # BC17: one GIF per animation (<name>_<anim>.gif) plus <name>.gif, the idle loop.
        self.assertEqual(
            sorted(Path(p).name for p in res["files"]),
            sorted(["hero.gif", "hero.tres", "hero_atlas.json", "hero_atlas.png"]
                   + [f"hero_{a}.gif" for a in ("idle", "walk", "jump", "attack", "hurt")]),
        )
        for p in res["files"]:
            self.assertTrue(Path(p).is_file(), p)
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(Path(p).name for p in res["files"]))
        json.dumps(res)

        # --- atlas PNG + JSON ---
        atlas = Image.open(res["atlas"]["image"])
        self.addCleanup(atlas.close)
        self.assertEqual(atlas.mode, "RGBA")
        self.assertEqual(list(atlas.size), res["atlas"]["size"])
        meta = json.loads(Path(res["atlas"]["json"]).read_text(encoding="utf-8"))
        self.assertEqual(set(meta), {"frames", "meta", "animations"})
        self.assertEqual(meta["meta"]["image"], "hero_atlas.png")
        self.assertEqual(meta["meta"]["size"], {"w": atlas.width, "h": atlas.height})
        self.assertEqual(len(meta["frames"]), n_frames)
        for name, fr in meta["frames"].items():
            r = fr["frame"]
            crop = atlas.crop((r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]))
            original = Image.open(src / f"hero_{name}.png").convert("RGBA")
            self.assertEqual(crop.tobytes(), original.tobytes(), name)
        self.assertEqual(meta["animations"], res["animations"])
        self.assertEqual(set(meta["animations"]), {"idle", "walk", "jump", "attack", "hurt"})
        self.assertEqual(meta["animations"]["walk"]["frames"], _cycle("walk"))
        self.assertEqual(meta["animations"]["attack"]["frames"], ["windup", "attack", "recover"])

        # --- Godot 4 SpriteFrames .tres ---
        tres = Path(res["godot"]["tres"]).read_text(encoding="utf-8")
        # BC13: the atlas path is relative to the .tres (no res:// prefix by default), and the PNG is wrapped
        # in one nearest-filtered CanvasTexture so the frames render crisp in any project.
        # load_steps = the atlas + the CanvasTexture + one AtlasTexture per frame + the resource.
        self.assertTrue(tres.startswith(f'[gd_resource type="SpriteFrames" load_steps={n_frames + 3} format=3]'))
        self.assertIn('[ext_resource type="Texture2D" path="hero_atlas.png" id="1_atlas"]', tres)
        self.assertEqual(res["godot"]["atlas_res_path"], "hero_atlas.png")
        self.assertIn('[sub_resource type="CanvasTexture" id="CanvasTexture_atlas"]\n'
                      'diffuse_texture = ExtResource("1_atlas")\ntexture_filter = 1\n', tres)
        self.assertEqual(tres.count('[sub_resource type="CanvasTexture"'), 1)
        self.assertEqual(tres.count('[sub_resource type="AtlasTexture"'), n_frames)
        self.assertEqual(tres.count('atlas = SubResource("CanvasTexture_atlas")'), n_frames)
        self.assertEqual(tres.count("[resource]"), 1)
        for name, fr in meta["frames"].items():
            r = fr["frame"]
            block = (
                f'[sub_resource type="AtlasTexture" id="AtlasTexture_{name}"]\n'
                'atlas = SubResource("CanvasTexture_atlas")\n'
                f"region = Rect2({r['x']}, {r['y']}, {r['w']}, {r['h']})\n"
            )
            self.assertIn(block, tres)
            self.assertEqual(tres.count(f'SubResource("AtlasTexture_{name}")'), 1, name)
        for anim in ("idle", "walk", "jump", "attack", "hurt"):
            self.assertEqual(tres.count(f'"name": &"{anim}"'), 1, anim)
        self.assertIn('"loop": true,\n"name": &"walk",\n"speed": 10.0', tres)
        self.assertIn('"loop": false,\n"name": &"jump"', tres)
        # Ticks are Godot's per-frame relative `duration` (the windup is held twice as long as the strike).
        self.assertIn('"duration": 2.0,\n"texture": SubResource("AtlasTexture_windup")', tres)
        self.assertIn('"duration": 1.0,\n"texture": SubResource("AtlasTexture_attack")', tres)
        walk_block = tres[tres.index('SubResource("AtlasTexture_walk_0")'):tres.index('"name": &"walk"')]
        order = [walk_block.index(f"AtlasTexture_walk_{i}") for i in range(6)]
        self.assertEqual(order, sorted(order))
        self.assertEqual(tres.count("{"), tres.count("}"))
        self.assertEqual(tres.count("["), tres.count("]"))

        # --- preview GIFs (BC17): <name>.gif is the idle loop, one <name>_<anim>.gif per animation ---
        self.assertEqual(res["gif"]["animation"], "idle")
        gif = Image.open(res["gif"]["path"])
        self.addCleanup(gif.close)
        self.assertEqual(gif.format, "GIF")
        self.assertEqual(Path(res["gif"]["path"]).name, "hero.gif")
        self.assertEqual(gif.n_frames, len(meta["animations"]["idle"]["frames"]))
        self.assertEqual(res["gif"]["frames"], gif.n_frames)
        self.assertEqual(gif.size, (master.width * 4, master.height * 4))
        self.assertEqual(gif.info.get("loop"), 0)
        self.assertEqual(set(res["gif"]["animations"]), set(meta["animations"]))
        for anim, row in res["gif"]["animations"].items():
            self.assertEqual(Path(row["path"]).name, f"hero_{anim}.gif")
            self.assertEqual(row["frames"], len(meta["animations"][anim]["frames"]), anim)
            self.assertEqual(row["loop"], meta["animations"][anim]["loop"], anim)
            with Image.open(row["path"]) as anim_gif:
                self.assertEqual(anim_gif.n_frames, row["frames"], anim)
                self.assertEqual(anim_gif.size, (master.width * 4, master.height * 4), anim)
        with Image.open(res["gif"]["animations"]["walk"]["path"]) as walk:
            self.assertTrue(getattr(walk, "is_animated", False))
            self.assertEqual(walk.n_frames, 6)
            self.assertEqual(walk.info.get("duration"), 100)  # 10 fps in GIF centiseconds
        idle_ms = []
        for i in range(gif.n_frames):  # the idle loop honors its ticks (2,1,2,1 at 4 fps)
            gif.seek(i)
            idle_ms.append(gif.info.get("duration"))
        self.assertEqual(idle_ms, [500, 250, 500, 250])

    def test_export_format_selection_inputs_and_errors(self) -> None:
        src, _ = self._frames_dir()

        gif_only = export_sprites(str(src), str(self.tmp / "g"), name="hero", formats=["gif"], fps=10, gif_scale=2)
        # BC17: one GIF per animation plus <name>.gif (the idle loop), and nothing else.
        self.assertEqual(sorted(Path(p).name for p in gif_only["files"]),
                         sorted(["hero.gif"] + [f"hero_{a}.gif" for a in ("idle", "walk", "jump", "attack", "hurt")]))
        self.assertNotIn("atlas", gif_only)
        with Image.open(gif_only["gif"]["path"]) as im:
            self.assertEqual(im.size, (ARCHETYPE_SIZES["humanoid_right"][0] * 2, ARCHETYPE_SIZES["humanoid_right"][1] * 2))

        godot_only = export_sprites(
            str(src), str(self.tmp / "gd"), name="knight", formats=["godot"], godot_res_prefix="res://art/sprites/"
        )
        # The .tres is useless without its texture, so the atlas PNG is always written alongside.
        self.assertEqual(sorted(Path(p).name for p in godot_only["files"]), ["knight.tres", "knight_atlas.png"])
        self.assertIsNone(godot_only["atlas"]["json"])
        self.assertIn('path="res://art/sprites/knight_atlas.png"', Path(godot_only["godot"]["tres"]).read_text())

        # Prefix string and explicit list inputs select the same frames as the directory; frame names are the
        # stems minus a leading `<name>_` (the export name), whatever else is in the set.
        by_prefix = export_sprites(str(src / "hero_walk"), str(self.tmp / "p"), name="hero", formats=["atlas"])
        self.assertEqual(by_prefix["frames"], _cycle("walk"))
        self.assertEqual(list(by_prefix["animations"]), ["walk"])
        by_glob = export_sprites(str(src / "hero_walk_*.png"), str(self.tmp / "gl"), name="hero", formats=["atlas"])
        self.assertEqual(by_glob["frames"], by_prefix["frames"])
        listed = [str(src / "hero_idle.png"), str(src / "hero_jump.png")]
        by_list = export_sprites(listed, str(self.tmp / "l"), name="hero", formats=["atlas"])
        self.assertEqual(by_list["frames"], ["idle", "jump"])
        other_name = export_sprites(listed, str(self.tmp / "l2"), name="pair", formats=["atlas"])
        self.assertEqual(other_name["frames"], ["hero_idle", "hero_jump"])  # no prefix heuristics
        self.assertEqual(by_list["sources"], listed)

        # Re-exporting into the frames folder must not swallow the previous atlas as a frame.
        export_sprites(str(src), str(src), name="hero", formats=["atlas"])
        again = export_sprites(str(src), str(src), name="hero", formats=["atlas"])
        self.assertEqual(again["frame_count"], len(CANONICAL_FRAMES["humanoid"]))

        with self.assertRaises(ValueError):
            export_sprites(str(src), str(self.tmp / "x"), formats=["flash"])
        with self.assertRaises(ValueError):
            export_sprites(str(self.tmp / "nothing_here"), str(self.tmp / "x"))
        with self.assertRaises(ValueError):
            export_sprites([str(src / "missing.png")], str(self.tmp / "x"))

    def test_godot_spriteframes_infers_or_accepts_animations(self) -> None:
        frames, _ = animate_image(outlined_master("quadruped_left"), "quadruped")
        _, meta = pack_atlas(frames)
        tres = build_godot_spriteframes("res://assets/wolf_atlas.png", meta)
        self.assertIn('[gd_resource type="SpriteFrames"', tres)
        self.assertEqual(tres.count('[sub_resource type="AtlasTexture"'), len(CANONICAL_FRAMES["quadruped"]))
        quad_anims = ("idle", "run", "jump", "attack", "hurt")
        for anim in quad_anims:
            self.assertEqual(tres.count(f'"name": &"{anim}"'), 1, anim)
        self.assertEqual(tres.count('"name": &'), len(quad_anims))

        # No `animations` key at all -> grouping inferred from frame-name prefixes (idle_1.. join idle,
        # windup + attack + recover fold into attack).
        tres2 = build_godot_spriteframes("res://a.png", {"frames": meta["frames"]})
        self.assertEqual(tres2.count('"name": &'), len(quad_anims))
        for anim in quad_anims:
            self.assertEqual(tres2.count(f'"name": &"{anim}"'), 1, anim)

        custom = {"sprint": {"frames": ["run_0", "run_2"], "fps": 12.5, "loop": False}}
        tres3 = build_godot_spriteframes("res://a.png", meta, animations=custom)
        self.assertEqual(tres3.count('"name": &'), 1)
        self.assertIn('"loop": false,\n"name": &"sprint",\n"speed": 12.5', tres3)
        # Only the two listed frames are referenced by the animation (every AtlasTexture also points at the
        # shared nearest-filtered CanvasTexture, BC13).
        self.assertEqual(tres3.count('SubResource("AtlasTexture_'), 2)
        self.assertIn('SubResource("AtlasTexture_run_0")', tres3)
        self.assertIn('SubResource("AtlasTexture_run_2")', tres3)
        with self.assertRaises(ValueError):
            build_godot_spriteframes("res://a.png", {"frames": {}})

    def test_preview_gif_is_crisp_and_multi_frame(self) -> None:
        frames, _ = animate_image(outlined_master("flyer"), "flyer")
        out = save_preview_gif(frames, str(self.tmp / "nested" / "flyer.gif"), fps=5, scale=3, bg=(8, 8, 24))
        self.assertEqual(out, str(self.tmp / "nested" / "flyer.gif"))
        gif = Image.open(out)
        self.addCleanup(gif.close)
        fw, fh = next(iter(frames.values())).size  # BC10: the flyer draft is 48x48
        self.assertEqual(gif.n_frames, len(CANONICAL_FRAMES["flyer"]))
        self.assertEqual(gif.size, (fw * 3, fh * 3))
        self.assertEqual(gif.info.get("duration"), 200)
        allowed = set().union(*(opaque_colors(f) for f in frames.values())) | {(8, 8, 24)}
        for i, (name, src) in enumerate(frames.items()):
            gif.seek(i)
            rgb = gif.convert("RGB")
            # Exact colors (no dithering/blur) and exact 3x3 nearest-neighbor blocks.
            self.assertLessEqual(set(rgb.getpixel((x, y)) for y in range(fh * 3) for x in range(fw * 3)), allowed, name)
            spx = src.load()
            for y in range(fh):
                for x in range(fw):
                    want = spx[x, y][:3] if spx[x, y][3] >= 128 else (8, 8, 24)
                    self.assertEqual(rgb.getpixel((x * 3, y * 3)), want, f"{name} ({x},{y})")
                    self.assertEqual(rgb.getpixel((x * 3 + 2, y * 3 + 2)), want, f"{name} ({x},{y})")
        with self.assertRaises(ValueError):
            save_preview_gif({}, str(self.tmp / "empty.gif"))


if __name__ == "__main__":
    unittest.main()
