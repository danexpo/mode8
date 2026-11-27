"""Offline unit tests for Mode 8 animation rigs, tiles/props, drafts, and engine export."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from mode8.anim import (
    RIGS,
    _strip_outline,
    animate_image,
    animate_sprite,
    get_rig_metadata,
    infer_animations,
    validate_rig_spec,
)
from mode8.drafts import ARCHETYPES, make_draft, make_draft_image
from mode8.export import build_godot_spriteframes, export_sprites, pack_atlas, save_preview_gif
from mode8.lint import add_outer_outline, lint_sprite
from mode8.pixelize import load_palette_set
from mode8.tile import ANIMATED_KINDS, TILE_KINDS, generate_tile, generate_tile_image

REPO_ROOT = Path(__file__).resolve().parent.parent
PALETTES_DIR = REPO_ROOT / "artkit" / "palettes"
HERO_PAL = str(PALETTES_DIR / "nes_crimson_hero.gpl")
BLACK = (0, 0, 0)

CANONICAL_FRAMES = {
    "humanoid": ["idle", "walk_0", "walk_1", "walk_2", "walk_3", "jump", "windup", "attack", "hurt"],
    "quadruped": ["idle", "run_0", "run_1", "run_2", "run_3"],
    "boss_quadruped": ["idle", "breath", "charge_0", "charge_1", "charge_2", "charge_3", "cast"],
    "flyer": ["idle", "bob", "flare"],
}
RIG_ARCHETYPE = {
    "humanoid": ("humanoid_right", "right"),
    "quadruped": ("quadruped_left", "left"),
    "boss_quadruped": ("boss_quadruped_left", "left"),
    "flyer": ("flyer", None),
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
            # Motion frames really move.
            for name in expected[1:]:
                self.assertNotEqual(frames[name].tobytes(), frames["idle"].tobytes(), f"{rig}/{name} == idle")

    def test_animate_sprite_writes_canonical_files_that_pass_lint(self) -> None:
        for rig, expected in CANONICAL_FRAMES.items():
            arch, facing = RIG_ARCHETYPE[rig]
            master_path = self.tmp / f"{rig}.png"
            outlined_master(arch).save(master_path)
            out_dir = self.tmp / f"anim_{rig}"
            res = animate_sprite(str(master_path), rig, str(out_dir), prefix="unit", facing=facing)
            self.assertEqual(res["frame_names"], expected)
            self.assertEqual([Path(p).name for p in res["frames"]], [f"unit_{n}.png" for n in expected])
            self.assertEqual(res["animations"], get_rig_metadata(rig)["animations"])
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
        hum = get_rig_metadata("humanoid")["animations"]
        self.assertEqual(hum["idle"], {"frames": ["idle"], "fps": 4, "loop": True})
        self.assertEqual(hum["walk"], {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": True})
        self.assertEqual(hum["attack"]["frames"], ["windup", "attack"])
        self.assertFalse(hum["jump"]["loop"])
        self.assertEqual(get_rig_metadata("quadruped")["animations"]["run"]["frames"], CANONICAL_FRAMES["quadruped"][1:])
        # Returned metadata is a copy: mutating it must not corrupt later calls.
        hum["walk"]["frames"].clear()
        self.assertEqual(len(get_rig_metadata("humanoid")["animations"]["walk"]["frames"]), 4)
        with self.assertRaises(ValueError):
            get_rig_metadata("centaur")

    def test_frames_filter_accepts_frame_and_animation_names(self) -> None:
        master = outlined_master("humanoid_right")
        frames, meta = animate_image(master, "humanoid", frames_filter=["walk", "idle"])
        self.assertEqual(list(frames), ["idle", "walk_0", "walk_1", "walk_2", "walk_3"])
        self.assertEqual(set(meta["animations"]), {"idle", "walk"})
        frames, meta = animate_image(master, "humanoid", frames_filter=["attack"])
        self.assertEqual(list(frames), ["attack"])
        self.assertEqual(meta["animations"], {"attack": {"frames": ["attack"], "fps": 10, "loop": False}})
        with self.assertRaises(ValueError):
            animate_image(master, "humanoid", frames_filter=["moonwalk"])
        with self.assertRaises(ValueError):
            animate_image(master, "no_such_rig")

        master_path = self.tmp / "hero.png"
        master.save(master_path)
        res = animate_sprite(str(master_path), "humanoid", str(self.tmp / "f"), frames_filter=["jump", "hurt"])
        self.assertEqual([Path(p).name for p in res["frames"]], ["hero_jump.png", "hero_hurt.png"])
        self.assertEqual(sorted(p.name for p in (self.tmp / "f").iterdir()), ["hero_hurt.png", "hero_jump.png"])

    def test_infer_animations_from_prefixes(self) -> None:
        anims = infer_animations(["attack", "idle", "jump", "walk_0", "walk_1", "walk_10", "walk_2", "windup"], fps=12)
        self.assertEqual(anims["walk"], {"frames": ["walk_0", "walk_1", "walk_2", "walk_10"], "fps": 12, "loop": True})
        self.assertEqual(anims["attack"], {"frames": ["windup", "attack"], "fps": 12, "loop": False})
        self.assertEqual(anims["idle"], {"frames": ["idle"], "fps": 6, "loop": True})
        self.assertFalse(anims["jump"]["loop"])
        self.assertNotIn("windup", anims)
        self.assertEqual(infer_animations(["run1", "run2"])["run"]["frames"], ["run1", "run2"])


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

        only, meta = animate_image(master, None, rig_spec=spec, frames_filter=["lean"])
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
        palettes = sorted(PALETTES_DIR.glob("*.gpl"))
        self.assertGreaterEqual(len(palettes), 8)
        for pal in palettes:
            pal_set = load_palette_set(str(pal))
            for kind in TILE_KINDS:
                out = self.tmp / pal.stem / f"{kind}.png"
                res = generate_tile(
                    kind, str(out), palette_path=str(pal), src_sprite=str(hero) if kind == "hud_portrait" else None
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
        for pal in (None, str(PALETTES_DIR / "nes_flame_prop.gpl")):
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
            res = generate_tile(kind, str(out), src_sprite=str(hero) if kind == "hud_portrait" else None)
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
        with self.assertRaises(ValueError):
            generate_tile_image("lava_lamp")
        with self.assertRaises(ValueError):
            generate_tile_image("hud_portrait")

    def test_size_is_respected_for_every_kind(self) -> None:
        pal = str(PALETTES_DIR / "nes_master_gothic.gpl")
        hero_img = outlined_master("humanoid_right")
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
            if kind not in ("brick", "hud_portrait"):
                # Fixed-layout props scale with crisp nearest-neighbor: no new colors, exact 2x blocks.
                self.assertEqual(opaque_colors(big), opaque_colors(native), kind)
                self.assertEqual(big.resize(native.size, Image.NEAREST).tobytes(), native.tobytes(), kind)
        # Brick is synthesized directly: a 32x32 tile is the 16x16 tile repeated, not upscaled.
        b16, _, _ = generate_tile_image("brick", pal)
        b32, _, _ = generate_tile_image("brick", pal, (32, 32))
        for ox in (0, 16):
            for oy in (0, 16):
                self.assertEqual(b32.crop((ox, oy, ox + 16, oy + 16)).tobytes(), b16.tobytes())
        res = generate_tile("gem", str(self.tmp / "gem_big.png"), palette_path=pal, size=(26, 24))
        self.assertEqual(res["size"], [26, 24])
        self.assertEqual(Image.open(res["out"]).size, (26, 24))


class TestDrafts(TmpCase):
    def test_new_generic_drafts_pass_lint(self) -> None:
        sizes = {"slime": (24, 20), "knight_right": (32, 36), "knight_left": (32, 36)}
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

    def test_archetype_registry_and_in_memory_api(self) -> None:
        for arch in ("humanoid_right", "humanoid_left", "quadruped_left", "quadruped_right",
                     "boss_quadruped_left", "boss_quadruped_right", "flyer", "shrine",
                     "slime", "knight_right", "knight_left"):
            self.assertIn(arch, ARCHETYPES)
        self.assertEqual(len(ARCHETYPES), 11)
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
            lint = lint_sprite(str(p), size=(32, 36), palette=HERO_PAL)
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
        self.assertEqual(meta["animations"]["walk"]["frames"], ["walk_0", "walk_1", "walk_2", "walk_3"])
        self.assertEqual(meta["frames"]["walk_0"]["duration"], 125)
        self.assertEqual(meta["frames"]["idle"]["duration"], 250)
        self.assertIn({"name": "walk", "from": 1, "to": 4, "direction": "forward"}, meta["meta"]["frameTags"])
        # Compact: far smaller than a single strip, and roughly square.
        self.assertLess(max(atlas.size), 9 * 32)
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
        self.assertEqual(res["frame_count"], 9)
        self.assertEqual(sorted(res["frames"]), sorted(CANONICAL_FRAMES["humanoid"]))
        self.assertEqual(res["skipped"], [str(src / "hero.png")])  # bare master is not a frame
        self.assertEqual(
            sorted(Path(p).name for p in res["files"]),
            ["hero.gif", "hero.tres", "hero_atlas.json", "hero_atlas.png"],
        )
        for p in res["files"]:
            self.assertTrue(Path(p).is_file(), p)
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(Path(p).name for p in res["files"]))
        json.dumps(res)

        # --- atlas PNG + JSON ---
        atlas = Image.open(res["atlas"]["image"])
        self.assertEqual(atlas.mode, "RGBA")
        self.assertEqual(list(atlas.size), res["atlas"]["size"])
        meta = json.loads(Path(res["atlas"]["json"]).read_text(encoding="utf-8"))
        self.assertEqual(set(meta), {"frames", "meta", "animations"})
        self.assertEqual(meta["meta"]["image"], "hero_atlas.png")
        self.assertEqual(meta["meta"]["size"], {"w": atlas.width, "h": atlas.height})
        self.assertEqual(len(meta["frames"]), 9)
        for name, fr in meta["frames"].items():
            r = fr["frame"]
            crop = atlas.crop((r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]))
            original = Image.open(src / f"hero_{name}.png").convert("RGBA")
            self.assertEqual(crop.tobytes(), original.tobytes(), name)
        self.assertEqual(meta["animations"], res["animations"])
        self.assertEqual(set(meta["animations"]), {"idle", "walk", "jump", "attack", "hurt"})
        self.assertEqual(meta["animations"]["walk"]["frames"], ["walk_0", "walk_1", "walk_2", "walk_3"])
        self.assertEqual(meta["animations"]["attack"]["frames"], ["windup", "attack"])

        # --- Godot 4 SpriteFrames .tres ---
        tres = Path(res["godot"]["tres"]).read_text(encoding="utf-8")
        self.assertTrue(tres.startswith('[gd_resource type="SpriteFrames" load_steps=11 format=3]'))
        self.assertIn('[ext_resource type="Texture2D" path="res://assets/hero_atlas.png" id="1_atlas"]', tres)
        self.assertEqual(res["godot"]["atlas_res_path"], "res://assets/hero_atlas.png")
        self.assertEqual(tres.count('[sub_resource type="AtlasTexture"'), 9)
        self.assertEqual(tres.count('atlas = ExtResource("1_atlas")'), 9)
        self.assertEqual(tres.count("[resource]"), 1)
        for name, fr in meta["frames"].items():
            r = fr["frame"]
            block = (
                f'[sub_resource type="AtlasTexture" id="AtlasTexture_{name}"]\n'
                'atlas = ExtResource("1_atlas")\n'
                f"region = Rect2({r['x']}, {r['y']}, {r['w']}, {r['h']})\n"
            )
            self.assertIn(block, tres)
            self.assertEqual(tres.count(f'SubResource("AtlasTexture_{name}")'), 1, name)
        for anim in ("idle", "walk", "jump", "attack", "hurt"):
            self.assertEqual(tres.count(f'"name": &"{anim}"'), 1, anim)
        self.assertIn('"loop": true,\n"name": &"walk",\n"speed": 8.0', tres)
        self.assertIn('"loop": false,\n"name": &"jump"', tres)
        walk_block = tres[tres.index('SubResource("AtlasTexture_walk_0")'):tres.index('"name": &"walk"')]
        order = [walk_block.index(f"AtlasTexture_walk_{i}") for i in range(4)]
        self.assertEqual(order, sorted(order))
        self.assertEqual(tres.count("{"), tres.count("}"))
        self.assertEqual(tres.count("["), tres.count("]"))

        # --- preview GIF ---
        gif = Image.open(res["gif"]["path"])
        self.assertEqual(gif.format, "GIF")
        self.assertTrue(getattr(gif, "is_animated", False))
        self.assertEqual(gif.n_frames, 9)
        self.assertEqual(res["gif"]["frames"], 9)
        self.assertEqual(gif.size, (master.width * 4, master.height * 4))
        self.assertEqual(gif.info.get("loop"), 0)
        self.assertEqual(gif.info.get("duration"), 120)

    def test_export_format_selection_inputs_and_errors(self) -> None:
        src, _ = self._frames_dir()

        gif_only = export_sprites(str(src), str(self.tmp / "g"), name="hero", formats=["gif"], fps=10, gif_scale=2)
        self.assertEqual([Path(p).name for p in gif_only["files"]], ["hero.gif"])
        self.assertNotIn("atlas", gif_only)
        self.assertEqual(Image.open(gif_only["gif"]["path"]).size, (64, 72))

        godot_only = export_sprites(
            str(src), str(self.tmp / "gd"), name="knight", formats=["godot"], godot_res_prefix="res://art/sprites/"
        )
        # The .tres is useless without its texture, so the atlas PNG is always written alongside.
        self.assertEqual(sorted(Path(p).name for p in godot_only["files"]), ["knight.tres", "knight_atlas.png"])
        self.assertIsNone(godot_only["atlas"]["json"])
        self.assertIn('path="res://art/sprites/knight_atlas.png"', Path(godot_only["godot"]["tres"]).read_text())

        # Prefix string and explicit list inputs select the same frames as the directory.
        by_prefix = export_sprites(str(src / "hero_walk"), str(self.tmp / "p"), name="walk", formats=["atlas"])
        self.assertEqual(by_prefix["frames"], ["walk_0", "walk_1", "walk_2", "walk_3"])
        self.assertEqual(list(by_prefix["animations"]), ["walk"])
        by_glob = export_sprites(str(src / "hero_walk_*.png"), str(self.tmp / "gl"), name="walk", formats=["atlas"])
        self.assertEqual(by_glob["frames"], by_prefix["frames"])
        listed = [str(src / "hero_idle.png"), str(src / "hero_jump.png")]
        by_list = export_sprites(listed, str(self.tmp / "l"), name="pair", formats=["atlas"])
        self.assertEqual(by_list["frames"], ["idle", "jump"])
        self.assertEqual(by_list["sources"], listed)

        # Re-exporting into the frames folder must not swallow the previous atlas as a frame.
        export_sprites(str(src), str(src), name="hero", formats=["atlas"])
        again = export_sprites(str(src), str(src), name="hero", formats=["atlas"])
        self.assertEqual(again["frame_count"], 9)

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
        self.assertEqual(tres.count('[sub_resource type="AtlasTexture"'), 5)
        self.assertIn('"name": &"idle"', tres)
        self.assertIn('"name": &"run"', tres)
        self.assertEqual(tres.count('"name": &'), 2)

        # No `animations` key at all -> grouping inferred from frame-name prefixes.
        tres2 = build_godot_spriteframes("res://a.png", {"frames": meta["frames"]})
        self.assertEqual(tres2.count('"name": &'), 2)
        self.assertIn('"name": &"run"', tres2)

        custom = {"sprint": {"frames": ["run_0", "run_2"], "fps": 12.5, "loop": False}}
        tres3 = build_godot_spriteframes("res://a.png", meta, animations=custom)
        self.assertEqual(tres3.count('"name": &'), 1)
        self.assertIn('"loop": false,\n"name": &"sprint",\n"speed": 12.5', tres3)
        self.assertEqual(tres3.count("SubResource("), 2)
        with self.assertRaises(ValueError):
            build_godot_spriteframes("res://a.png", {"frames": {}})

    def test_preview_gif_is_crisp_and_multi_frame(self) -> None:
        frames, _ = animate_image(outlined_master("flyer"), "flyer")
        out = save_preview_gif(frames, str(self.tmp / "nested" / "flyer.gif"), fps=5, scale=3, bg=(8, 8, 24))
        self.assertEqual(out, str(self.tmp / "nested" / "flyer.gif"))
        gif = Image.open(out)
        self.assertEqual(gif.n_frames, 3)
        self.assertEqual(gif.size, (72, 72))
        self.assertEqual(gif.info.get("duration"), 200)
        allowed = set().union(*(opaque_colors(f) for f in frames.values())) | {(8, 8, 24)}
        for i, (name, src) in enumerate(frames.items()):
            gif.seek(i)
            rgb = gif.convert("RGB")
            # Exact colors (no dithering/blur) and exact 3x3 nearest-neighbor blocks.
            self.assertLessEqual(set(rgb.getpixel((x, y)) for y in range(72) for x in range(72)), allowed, name)
            spx = src.load()
            for y in range(24):
                for x in range(24):
                    want = spx[x, y][:3] if spx[x, y][3] >= 128 else (8, 8, 24)
                    self.assertEqual(rgb.getpixel((x * 3, y * 3)), want, f"{name} ({x},{y})")
                    self.assertEqual(rgb.getpixel((x * 3 + 2, y * 3 + 2)), want, f"{name} ({x},{y})")
        with self.assertRaises(ValueError):
            save_preview_gif({}, str(self.tmp / "empty.gif"))


if __name__ == "__main__":
    unittest.main()
