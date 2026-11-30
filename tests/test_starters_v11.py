"""Starter templates (BC15, round-1 B-T5; rebuilt in round 2 wave B, B-T5): each a runnable Godot 4 demo scene.

Every template is scaffolded ONCE for the whole suite (:func:`shared_starters`, also used by
``tests/test_starters.py``); tests that change a project (running a ``next`` command) work on a copy.
Pure-Python checks always run: files, report, `next` commands, the curated masters (decision D1), one
palette with binary alpha and no stray #000000 (S4), depth (S3), pixel density (S4), the composed-scene
rules S1/S2 measured on the plan (the layout `main.tscn` is written from), bracket plates, light pools and
patrols. With Godot 4 the project loads with zero errors; with Godot + xvfb-run each `main.tscn` is
rendered for real and must equal Mode 8's own `preview.png` (exactly, except at most one level where a
translucent contact shadow blends), match its golden, and pass `tests/godot/starter_check.gd`: S1 support,
fixtures and brackets, S2 overlap and stairs, S3 depth, S4 grid, palette and outline, S5 real, life (lights
flicker with their flame, actors breathe, the enemy patrols without sliding) and a scripted walk.

Regenerate the goldens with ``MODE8_UPDATE_GOLDEN=1``.
"""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import godot_project as gp
from mode8 import starters
from mode8.pixelize import palette_colors, srgb_to_oklab
from mode8.project import Mode8Project
from mode8.starters import CAPTURE_FRAME, TEMPLATES, build_starter, check_spec, scaffold_project

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "godot" / "golden"
CHECK_GD = HERE / "godot" / "starter_check.gd"
RENDER_OK, RENDER_WHY = gp.render_support()
GODOT_OK = gp.find_godot() is not None

PALETTES = {"platformer": "nes_master_gothic", "topdown": "snes_16bit_overworld",
            "isometric": "isometric_terracotta", "scifi": "cyberpunk_neon"}
LEADS = {"platformer": "hero", "topdown": "hero", "isometric": "hero", "scifi": "mech"}
ENEMIES = {"platformer": "slime", "topdown": "slime", "isometric": "slime", "scifi": "blob"}
RULES = ["S1 support", "S1 fixtures", "S1 brackets", "S2 overlap", "S2 stairs", "S3 depth", "S4 grid", "S4 palette",
         "S4 outline", "S5 real", "life", "walk"]

_SHARED: dict = {}


def shared_starters() -> dict:
    """Scaffold every template once per process (cwd = the temp folder, so `next` starts with a relative cd).

    Returns ``{"base": Path, "reports": {t: report}, "plans": {t: (built, plan)}, "pals": {t: pals}}``.
    The projects are pristine: copy one (:func:`copy_project`) before running anything that writes to it.
    """
    if not _SHARED:
        base = Path(tempfile.mkdtemp(prefix="mode8_starters_shared_"))
        atexit.register(shutil.rmtree, base, True)
        cwd = os.getcwd()
        os.chdir(base)
        try:
            reports = {t: scaffold_project(base / t, t) for t in TEMPLATES}
        finally:
            os.chdir(cwd)
        pals = {t: starters._local_palettes(Mode8Project(base / t), t) for t in TEMPLATES}
        plans = {t: build_starter(t, pals[t]) for t in TEMPLATES}
        _SHARED.update(base=base, reports=reports, plans=plans, pals=pals)
    return _SHARED


def copy_project(template: str, dest: Path) -> Path:
    """A private copy of the shared scaffold of `template` at `dest` (a test may change it)."""
    shutil.copytree(shared_starters()["base"] / template, dest, symlinks=True)
    return dest


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_hashes(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def _palette_set(template: str) -> set[tuple[int, int, int]]:
    return {tuple(int(v) for v in c) for c in palette_colors(PALETTES[template])}


def _lab_stats(pixels: np.ndarray) -> dict:
    lab = srgb_to_oklab(pixels.astype(float))
    return {"L": float(lab[:, 0].mean()), "contrast": float(lab[:, 0].std()),
            "chroma": float(np.hypot(lab[:, 1], lab[:, 2]).mean())}


def _opaque(im: Image.Image) -> np.ndarray:
    a = np.asarray(im.convert("RGBA")).reshape(-1, 4)
    return a[a[:, 3] >= 128][:, :3]


def _shadow_mask(plan: dict) -> np.ndarray:
    """Viewport pixels a translucent contact shadow is drawn on (top-down / isometric)."""
    vw, vh = plan["viewport"]
    mask = np.zeros((vh, vw), dtype=bool)
    for t in plan["things"]:
        sh = t.get("shadow")
        if sh is None:
            continue
        a = (np.asarray(sh)[..., 3] > 0) & (np.asarray(sh)[..., 3] < 255)
        x0, y0 = t["x"] - t["pivot"][0], t["y"] - t["pivot"][1]
        for yy, xx in zip(*np.nonzero(a)):
            if 0 <= y0 + yy < vh and 0 <= x0 + xx < vw:
                mask[y0 + yy, x0 + xx] = True
    return mask


class _Scaffolded(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = shared_starters()
        cls.base, cls.reports, cls.plans, cls.pals = s["base"], s["reports"], s["plans"], s["pals"]

    def root(self, t: str) -> Path:
        return Path(self.reports[t]["project_root"])


class StarterFilesTest(_Scaffolded):
    def test_report_shape_and_files(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                rep = self.reports[t]
                root = self.root(t)
                self.assertEqual(rep["palette"], PALETTES[t])
                self.assertTrue(rep["pass"], rep["lint"])
                self.assertEqual(rep["skipped"], [])
                g = rep["godot"]
                self.assertTrue(g["written"])
                self.assertEqual(g["main_scene"], "godot/main.tscn")
                self.assertEqual(g["viewport"], [480, 270])
                for rel in g["files"] + [rep["preview"], rep["readme"]]:
                    self.assertFalse(os.path.isabs(rel), rel)
                    self.assertTrue((root / rel).is_file(), rel)
                for f in ("project.godot", "main.tscn", "player.gd", "enemy.gd", "art/tiles/tiles.tres",
                          "art/ui/ui_theme.tres", "art/font/font.fnt", f"art/{LEADS[t]}/{LEADS[t]}.tscn",
                          f"art/{LEADS[t]}/mode8_actor.gd", f"art/{ENEMIES[t]}/{ENEMIES[t]}.tscn"):
                    self.assertTrue((root / "godot" / f).is_file(), f)
                enemy = (root / "godot" / "enemy.gd").read_text(encoding="utf-8")
                self.assertIn(f'extends "res://art/{ENEMIES[t]}/mode8_actor.gd"', enemy)
                self.assertTrue(rep["outputs"]["ui_kit"]["files"])
                self.assertTrue(all(f.startswith("godot/art/ui/") for f in rep["outputs"]["ui_kit"]["files"]))
                json.dumps(rep)

    def test_next_commands_are_short_relative_and_run(self):
        from mode8 import cli

        parser = cli._build_parser()
        with tempfile.TemporaryDirectory(prefix="mode8_starters_v11_next_") as td:
            for t in TEMPLATES:
                with self.subTest(template=t):
                    cmds = self.reports[t]["next"]
                    self.assertEqual(cmds[0], f"cd {t}")
                    self.assertEqual(cmds[1], "godot -e --path godot")
                    self.assertEqual(cmds[2], "mode8 studio .")
                    self.assertLessEqual(len(cmds), 5)
                    for cmd in cmds:
                        for tok in shlex.split(cmd):
                            self.assertFalse(os.path.isabs(tok), cmd)
                            self.assertNotIn(str(self.base), tok)
                    mode8_cmds = [shlex.split(c) for c in cmds if c.startswith("mode8 ")]
                    for argv in mode8_cmds:
                        parser.parse_args(argv[1:])  # SystemExit on an invalid command
                    export = next(a for a in mode8_cmds if a[1] == "export")
                    self.assertEqual(export, ["mode8", "export", LEADS[t]])  # T5-5: the project knows the rest
                    self.assertLess(len(shlex.join(export)), 60)
                    # Run the export in a copy of the project: it rewrites the lead's Godot art in place.
                    root = copy_project(t, Path(td) / t)
                    cwd = os.getcwd()
                    os.chdir(root)
                    try:
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf):
                            rc = cli.main(export[1:])  # captured stdout is not a TTY: JSON envelope
                    finally:
                        os.chdir(cwd)
                    self.assertEqual(rc, 0, buf.getvalue()[-2000:])
                    self.assertEqual(json.loads(buf.getvalue())["out_dir"],
                                     str((root / "godot" / "art" / LEADS[t]).resolve()))
                    self.assertTrue((root / "godot" / "art" / LEADS[t] / f"{LEADS[t]}.tscn").is_file())

    def test_project_godot_is_pixel_correct(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                text = (self.root(t) / "godot" / "project.godot").read_text(encoding="utf-8")
                for line in ('run/main_scene="res://main.tscn"', "window/size/viewport_width=480",
                             "window/size/viewport_height=270", 'window/stretch/mode="viewport"',
                             'window/stretch/scale_mode="integer"', "textures/canvas_textures/default_texture_filter=0",
                             "2d/snap/snap_2d_transforms_to_pixel=true", 'renderer/rendering_method="gl_compatibility"'):
                    self.assertIn(line, text)

    def test_every_scene_reference_exists(self):
        for t in TEMPLATES:
            godot = self.root(t) / "godot"
            for res in sorted(godot.rglob("*.tres")) + sorted(godot.rglob("*.tscn")):
                with self.subTest(template=t, file=res.name):
                    for path in re.findall(r'\[ext_resource [^\]]*path="([^"]+)"', res.read_text(encoding="utf-8")):
                        if path.startswith("res://"):
                            target = godot / path[len("res://"):]
                        else:
                            target = res.parent / path
                        self.assertTrue(target.is_file(), f"{res.relative_to(godot)} -> {path}")

    def test_tileset_collision_terrains_and_variants(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                text = (self.root(t) / "godot" / "art" / "tiles" / "tiles.tres").read_text(encoding="utf-8")
                self.assertIn("texture_filter = 1", text)  # crisp in any project
                self.assertIn("/probability = ", text)     # weighted variants scatter (T3-1): no lattice
                view = self.plans[t][1]["view"]
                if view == "side":
                    self.assertIn("physics_layer_0/polygon_0/points", text)
                    self.assertIn("one_way = true", text)  # the shelf / catwalk is a one-way platform
                if t == "platformer":
                    self.assertIn("terrains_peering_bit/top_side", text)  # paint the ground as a terrain
                if view == "top":
                    self.assertIn("physics_layer_0/polygon_0/points", text)  # the pond is solid
                    names = re.findall(r'terrain_set_0/terrain_\d+/name = "([a-z_]+)"', text)
                    self.assertEqual(names, ["grass", "dirt", "water"])  # one set: grass over dirt and water
                    self.assertRegex(text, r"terrains_peering_bit/\w+ = 2")  # shore tiles name the water
                    self.assertIn("animation_frames_count = 2", text)  # the foam line moves
                if view == "iso":
                    self.assertIn("tile_shape = 1", text)
                main = (self.root(t) / "godot" / "main.tscn").read_text(encoding="utf-8")
                self.assertIn("tile_map_data = PackedByteArray(", main)
                self.assertIn('groups=["actor", "player", "focal"]', main)
                self.assertIn('groups=["actor", "enemy"]', main)
                self.assertIn('script = ExtResource("', main)

    def test_kit_pieces_are_the_new_kinds(self):
        """T3-3 to T3-6: real stairs, shelves on corbels, iso ground, the sci-fi kit (no stone, no wood)."""
        kinds = {t: {b.get("kind") for b in self.plans[t][0].values() if b.get("kind")} for t in TEMPLATES}
        self.assertTrue({"stair_step", "ledge_left", "ledge", "ledge_right", "torch", "ground_fill"}
                        <= kinds["platformer"])
        self.assertTrue({"grass", "dirt", "water", "tree", "tree_small", "bush", "rock", "flower"} <= kinds["topdown"])
        self.assertTrue({"iso_grass", "iso_paving", "iso_house", "iso_tree", "iso_crate", "iso_chest"}
                        <= kinds["isometric"])
        self.assertNotIn("iso_tile", kinds["isometric"])
        self.assertTrue({"hazard_stripe", "scifi_panel", "scifi_stair", "catwalk", "pipe", "vent", "scifi_door",
                         "wall_light", "scifi_crate"} <= kinds["scifi"])
        castle = {"wall_back", "window_arch", "door", "pillar", "ledge", "stair_step", "torch", "crate", "chest",
                  "ground_fill", "brick", "cobble"}
        self.assertEqual(kinds["scifi"] & castle, set())  # T3-6: no stone or wood in the station
        top = self.plans["topdown"][1]
        top_built = self.plans["topdown"][0]
        trees = {th["asset"] for th in top["things"] if top_built[th["asset"]]["kind"] in ("tree", "tree_small")}
        self.assertGreaterEqual(len(trees), 3)  # T3-4: three tree shapes, two sizes

    def test_characters_are_curated_masters(self):
        """D1: every hero and enemy is the reviewed generated master from mode8/starter_art, animated."""
        man = starters.starter_art_manifest()
        for t in TEMPLATES:
            project = Mode8Project(self.root(t))
            for role, name in (("hero", LEADS[t]), ("enemy", ENEMIES[t])):
                with self.subTest(template=t, role=role):
                    e = starters.starter_art_entry(t, role)
                    self.assertEqual(e["status"], "shipped")
                    self.assertEqual(e["starter_asset"], name)
                    sc = project.get_asset(name)["sidecar"]
                    self.assertEqual(sc["starter_art"], e["id"])
                    self.assertEqual(sc["prompt"], e["prompt"])
                    d = starters.STARTER_ART_DIR / e["id"]
                    for f in ("master.png", "draft.png"):
                        with Image.open(d / f) as a, Image.open(self.root(t) / "assets" / name / f) as b:
                            self.assertEqual(a.convert("RGBA").tobytes(), b.convert("RGBA").tobytes(), f)
                    frames = project.get_asset(name)["frames"]
                    self.assertIn("idle_1", frames)  # breathes
                    self.assertTrue({"hop_0", "walk_0"} & set(frames))
        self.assertEqual(man["license"], "MIT")
        self.assertTrue((starters.STARTER_ART_DIR / "LICENSE").is_file())

    def test_preview_is_one_palette_and_the_planned_scene(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                with Image.open(self.root(t) / "preview.png") as im:
                    big = np.asarray(im.convert("RGB"))
                self.assertEqual(big.shape[:2], (540, 960))
                small = big[::2, ::2]
                self.assertTrue(np.array_equal(np.repeat(np.repeat(small, 2, 0), 2, 1), big))  # an exact 2x
                shadow = _shadow_mask(self.plans[t][1])
                cols = {tuple(int(v) for v in c) for c in np.unique(small[~shadow].reshape(-1, 3), axis=0)}
                self.assertEqual(cols - _palette_set(t), set())  # S4: one palette outside the shadow decals
                self.assertGreaterEqual(len(cols), 12)

    def test_every_texture_is_the_palette_with_binary_alpha(self):
        """S4 offline (starter_check.gd repeats it in Godot): every PNG Godot draws, no stray #000000."""
        for t in TEMPLATES:
            pal = _palette_set(t)
            for png in sorted((self.root(t) / "godot" / "art").rglob("*.png")):
                with self.subTest(template=t, png=png.name):
                    a = np.asarray(Image.open(png).convert("RGBA")).reshape(-1, 4)
                    vis = a[a[:, 3] > 0]
                    cols = {tuple(int(v) for v in c) for c in np.unique(vis[:, :3], axis=0)}
                    if png.parent.name == "shadows":  # a contact-shadow decal: one color, one alpha level
                        self.assertEqual(len(cols), 1)
                        self.assertEqual(len(np.unique(vis[:, 3])), 1)
                    else:
                        self.assertEqual(set(np.unique(vis[:, 3]).tolist()) - {255}, set())
                    self.assertEqual(cols - pal, set())

    def test_depth_reads(self):
        """S3: the background recedes (darker, flatter, less saturated than what you play with)."""
        for t in TEMPLATES:
            built, plan = self.plans[t]
            sheets = {s.id: s for s in plan["sheets"]}

            def layer(names):
                return np.concatenate([_opaque(sheets[sid].cell_image(cell)) for ly in plan["layers"]
                                       if ly["name"] in names for (sid, cell, _a) in ly["cells"].values()])

            hero = _lab_stats(_opaque(next(x for x in plan["things"] if x["player"])["image"]))
            sprites = _lab_stats(np.concatenate([_opaque(x["image"]) for x in plan["things"] if x["kind"] != "fixture"]))
            with self.subTest(template=t):
                if plan["view"] == "side":
                    back = _lab_stats(layer([ly["name"] for ly in plan["layers"] if not ly["collision"]]))
                    terrain = _lab_stats(layer(["Terrain"]))
                    self.assertLess(back["L"], terrain["L"])
                    self.assertLess(back["L"], hero["L"])
                    self.assertLess(back["contrast"], terrain["contrast"] * 1.25)
                    self.assertLess(back["chroma"], sprites["chroma"])
                else:  # the ground is the stage: the hero must out-contrast it
                    ground = _lab_stats(layer([plan["layers"][0]["name"]]))
                    self.assertGreater(hero["contrast"], ground["contrast"] * 0.9)
                self.assertGreater(hero["contrast"], 0.15)

    def test_offline_scene_rules(self):
        """S1/S2/S3/S4 measured on the plan (no Godot needed); starter_check.gd repeats them with physics."""
        for t in TEMPLATES:
            built, plan = self.plans[t]
            spec = check_spec(plan, built, self.pals[t][None])
            tw, th = plan["tile"]
            vw, vh = plan["viewport"]
            inks = {}
            for thing in spec["things"]:
                x0, y0, x1, y1 = thing["ink"]
                inks[thing["name"]] = (thing["x"] + x0, thing["y"] + y0, thing["x"] + x1, thing["y"] + y1)
            with self.subTest(template=t, rule="S2 things"):
                names = list(inks)
                for i, a in enumerate(names):
                    for b in names[i + 1:]:
                        ra, rb = inks[a], inks[b]
                        overlap = min(ra[2], rb[2]) > max(ra[0], rb[0]) and min(ra[3], rb[3]) > max(ra[1], rb[1])
                        self.assertFalse(overlap, f"{a} and {b} overlap")
            solid_cells = {c for ly in plan["layers"] if ly["collision"] for c in ly["cells"]}
            with self.subTest(template=t, rule="S1 support"):
                for thing in spec["things"]:
                    if thing["kind"] == "fixture":
                        continue
                    if plan["view"] == "side":
                        for fx in thing["feet"]:
                            x = thing["x"] + fx
                            cell = (x // tw, thing["y"] // th)
                            # the walkable surface of a cell sits `surfaces[cell]` px below its top (grass lip)
                            on_ground = any(plan["surfaces"].get((x // tw, r)) is not None
                                            and r * th + plan["surfaces"][(x // tw, r)] == thing["y"]
                                            for r in {thing["y"] // th, (thing["y"] - 1) // th})
                            on_thing = any(r[0] <= x < r[2] and r[1] == thing["y"] for r in inks.values())
                            self.assertTrue(on_ground or on_thing, f"{thing['name']} floats at x={x} (cell {cell})")
                    else:
                        floor = plan["layers"][0]["cells"]
                        if plan["view"] == "iso":
                            continue  # the iso floor covers the whole screen; starter_check.gd maps cells
                        cell = (thing["x"] // tw, (thing["y"] - 1) // th)
                        self.assertIn(cell, floor, thing["name"])
                        self.assertNotIn(cell, solid_cells, thing["name"])
            with self.subTest(template=t, rule="S3/S4 focal"):
                focal = [x for x in spec["things"] if "focal" in x["groups"]]
                self.assertEqual(len(focal), 1)
                r = inks[focal[0]["name"]]
                self.assertTrue(0 <= r[0] and 0 <= r[1] and r[2] <= vw and r[3] <= vh)
                tall = (r[3] - r[1]) / spec["density_unit"]
                self.assertTrue(spec["density"][0] <= tall <= spec["density"][1], tall)
            with self.subTest(template=t, rule="S1 fixtures and brackets"):
                back = next((ly for ly in plan["layers"] if ly["name"] == "Back"), None)
                for thing in spec["things"]:
                    if thing["kind"] != "fixture":
                        continue
                    x0, y0, x1, y1 = inks[thing["name"]]
                    for cx, cy in ((x0, y0), (x1 - 1, y0), (x0, y1 - 1), (x1 - 1, y1 - 1)):
                        cell = (cx // tw, cy // th)
                        self.assertIn(cell, back["cells"], thing["name"])
                        self.assertNotIn(list(back["cells"][cell][1]), spec["no_fixture_cells"], thing["name"])
                        self.assertNotIn(cell, solid_cells, thing["name"])
                    # The plate is solid in EVERY frame (the flame flickers, the bracket does not), at least 3x3.
                    mx, my, mw, mh = thing["mount"]
                    self.assertGreaterEqual(min(mw, mh), 3)
                    pl = next(p for p in plan["things"] if p["name"] == thing["name"])
                    px, py = pl["pivot"]
                    for fr in (built[pl["asset"]]["frames"] or {"m": built[pl["asset"]]["master"]}).values():
                        a = np.asarray(fr.convert("RGBA"))[..., 3]
                        self.assertTrue((a[py + my:py + my + mh, px + mx:px + mx + mw] >= 128).all(), thing["name"])

    def test_life_lights_breathing_and_patrols(self):
        """Lights flicker with their flame (palette-locked pools), actors breathe, the enemy patrols on hops."""
        for t in TEMPLATES:
            built, plan = self.plans[t]
            pal = _palette_set(t)
            with self.subTest(template=t):
                for th in plan["things"]:
                    if th["kind"] == "actor":
                        anims = built[th["asset"]]["animations"]
                        self.assertGreaterEqual(len(anims["idle"]["frames"]), 2, th["name"])
                enemy = next(th for th in plan["things"] if th.get("patrol"))
                p = enemy["patrol"]
                self.assertEqual(p["animation"], "hop")  # every starter enemy is a slime on the blob rig
                self.assertTrue(p["move_frames"])
                self.assertEqual(p["distance"] % starters.HOP_PX, 0)
                if plan["view"] == "side":
                    lights = plan["lights"]
                    self.assertEqual(len(lights), len([th for th in plan["things"] if th["kind"] == "fixture"]))
                    for light in lights:
                        fixture = next(th for th in plan["things"] if th["name"] == light["fixture"])
                        self.assertEqual(light["fps"], fixture["fps"])
                        self.assertEqual(len(light["frames"]), 2)
                        lit = [np.asarray(f) for f in light["frames"]]
                        self.assertGreater((lit[0][..., 3] == 255).sum(), (lit[1][..., 3] == 255).sum())  # flickers
                        for f in lit:
                            self.assertEqual(set(np.unique(f[..., 3]).tolist()) - {0, 255}, set())
                            cols = {tuple(int(v) for v in c) for c in np.unique(f[f[..., 3] > 0][:, :3], axis=0)}
                            self.assertEqual(cols - pal, set())

    def test_variant_palettes_keep_the_colors(self):
        rep = self.reports["scifi"]
        self.assertEqual(set(rep["palette_variants"]), {"dim"})
        base = palette_colors(rep["palette_path"])
        for path in rep["palette_variants"].values():
            self.assertEqual([tuple(c) for c in palette_colors(path)], [tuple(c) for c in base])
        sc = Mode8Project(self.root("scifi")).get_asset("wall")["sidecar"]
        self.assertEqual(sc["palette"], "cyberpunk_neon_dim")

    def test_readme(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                text = (self.root(t) / "README.md").read_text(encoding="utf-8")
                self.assertIn("godot -e --path godot", text)
                self.assertIn("--import", text)  # a fresh project must import its art before it plays
                self.assertIn(PALETTES[t], text)
                self.assertIn("![preview](preview.png)", text)
                self.assertIn("enemy.gd", text)
                self.assertNotIn(str(self.base), text)


class StarterRerunTest(unittest.TestCase):
    def test_deterministic_and_rerun_keeps_edits_force_rewrites(self):
        with tempfile.TemporaryDirectory(prefix="mode8_starters_v11_rerun_") as td:
            a = copy_project("platformer", Path(td) / "a")
            b = shared_starters()["base"] / "platformer"
            hb = _tree_hashes(b / "godot")
            main = a / "godot" / "main.tscn"
            main.write_text(main.read_text(encoding="utf-8") + "\n; my edit\n", encoding="utf-8")
            (a / "README.md").write_text("mine\n", encoding="utf-8")
            again = scaffold_project(a, "platformer")
            self.assertFalse(again["godot"]["written"])
            self.assertFalse(again["outputs"]["readme"]["written"])
            self.assertIn("; my edit", main.read_text(encoding="utf-8"))
            self.assertEqual((a / "README.md").read_text(encoding="utf-8"), "mine\n")
            forced = scaffold_project(a, "platformer", force=True)
            self.assertTrue(forced["godot"]["written"])
            self.assertEqual(_tree_hashes(a / "godot"), hb)
            self.assertEqual(_sha(a / "preview.png"), _sha(b / "preview.png"))


@unittest.skipUnless(GODOT_OK, "Godot 4 is not installed (put `godot` on PATH or set GODOT_BIN)")
class StarterGodotLoadTest(_Scaffolded):
    def test_every_resource_loads_with_zero_errors(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                res = gp.load_check(self.root(t) / "godot")
                self.assertEqual(res["errors"], [])
                self.assertEqual(res["failed"], [])
                self.assertTrue(res["ok"], res["log"][-10:])
                self.assertGreaterEqual(len(res["loaded"]), 20)


@unittest.skipUnless(RENDER_OK, RENDER_WHY or "rendering unavailable")
class StarterGodotRenderTest(_Scaffolded):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.captures, cls.checks = {}, {}
        script = CHECK_GD.read_text(encoding="utf-8")
        out = Path(tempfile.mkdtemp(prefix="mode8_starters_captures_"))
        atexit.register(shutil.rmtree, out, True)
        for t in TEMPLATES:
            godot = cls.base / t / "godot"
            cls.captures[t] = gp.capture(godot, "res://main.tscn", {f"starter_{t}": CAPTURE_FRAME}, out / "captures")
            spec_path = out / f"check_{t}.json"
            built, plan = cls.plans[t]
            spec_path.write_text(json.dumps(check_spec(plan, built, cls.pals[t][None])), encoding="utf-8")
            cls.checks[t] = gp.run_script(godot, script, [f"--mode8-check={spec_path}"],
                                          name="mode8_starter_check.gd", do_import=False)

    def _shot(self, t: str) -> np.ndarray:
        r = self.captures[t]
        self.assertTrue(r["ok"], r["errors"] or r["log"][-10:])
        return np.asarray(Image.open(r["files"][f"starter_{t}"]).convert("RGB"))

    def test_godot_render_equals_the_preview(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                shot = self._shot(t).astype(int)
                with Image.open(self.root(t) / "preview.png") as im:
                    preview = np.asarray(im.convert("RGB"))[::2, ::2].astype(int)
                delta = np.abs(shot - preview).max(-1)
                shadow = _shadow_mask(self.plans[t][1])
                self.assertEqual(int((delta[~shadow] > 0).sum()), 0,
                                 "pixels differ between Godot's render and preview.png")
                # A translucent shadow blends in 8 bits; llvmpipe and the preview may round one level apart.
                self.assertLessEqual(int(delta[shadow].max(initial=0)), 1)

    def test_capture_matches_golden(self):
        from mode8.verify import image_diff

        for t in TEMPLATES:
            with self.subTest(template=t):
                shot = self.captures[t]["files"].get(f"starter_{t}")
                self.assertIsNotNone(shot, self.captures[t]["errors"])
                golden = GOLDEN / f"starter_{t}.png"
                if os.environ.get("MODE8_UPDATE_GOLDEN"):
                    GOLDEN.mkdir(parents=True, exist_ok=True)
                    shutil.copy(shot, golden)
                self.assertTrue(golden.exists(), "golden missing: run with MODE8_UPDATE_GOLDEN=1")
                diff = image_diff(shot, str(golden), tolerance=8)
                self.assertTrue(diff["size_match"])
                self.assertLessEqual(diff["diff_pixels"], diff["total_pixels"] // 500, diff)
                img = self._shot(t)
                shadow = _shadow_mask(self.plans[t][1])
                cols = {tuple(int(v) for v in c) for c in np.unique(img[~shadow].reshape(-1, 3), axis=0)}
                self.assertEqual(cols - _palette_set(t), set())  # S4 on the real render

    def test_scene_rules_s1_to_s5_life_and_walk(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                r = self.checks[t]
                self.assertTrue(r["ok"], r["errors"] or r["log"][-15:])
                rep = r["report"]
                self.assertIsNotNone(rep, r["log"][-15:])
                self.assertEqual(sorted(rep["results"]), sorted(RULES))
                for rule, fails in rep["results"].items():
                    self.assertEqual(fails, [], f"{rule}: {fails}")
                self.assertTrue(rep["pass"])
                self.assertIn("walk", rep["notes"])
                self.assertRegex(rep["notes"]["life"], r"1 patrols")


if __name__ == "__main__":
    unittest.main()
