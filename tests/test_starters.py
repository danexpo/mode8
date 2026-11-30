"""Tests for mode8.starters.scaffold_project: deterministic genre starter projects (v0.9 track 9E; rebuilt in
quality round 1, BC15, and round 2 wave B with curated masters, the new kits and life -- the Godot project,
preview and README are covered by tests/test_starters_v11.py, whose shared scaffold this module reuses)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shlex
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mode8 import starters  # noqa: E402
from mode8.export import export_sprites  # noqa: E402
from mode8.lint import lint_image, lint_sprite  # noqa: E402
from mode8.project import Mode8Project  # noqa: E402
from mode8.starters import TEMPLATES, describe_templates, scaffold_project  # noqa: E402
from mode8.ui import UI_KINDS  # noqa: E402
from test_starters_v11 import copy_project, shared_starters  # noqa: E402

EXPECTED_PALETTES = {
    "platformer": "nes_master_gothic",
    "topdown": "snes_16bit_overworld",
    "isometric": "isometric_terracotta",
    "scifi": "cyberpunk_neon",
}
UI_ASSETS = [f"ui_{k}" for k in UI_KINDS]
EXPECTED_ASSETS = {
    "platformer": ["hero", "slime", "ground", "wall", "window", "pillar", "ledge_left", "ledge", "ledge_right", "stairs",
                   "door", "torch", "chest", "crate", "coin", "potion"],
    "topdown": ["hero", "slime", "grass", "dirt", "water", "oak", "pine", "birch", "sapling", "bush", "rock", "flower",
                "signpost", "chest", "heart", "coin", "gem"],
    "isometric": ["hero", "slime", "grass", "paving", "house", "oak", "pine", "birch", "crate", "chest", "bush", "flower",
                  "gem", "potion"],
    "scifi": ["mech", "blob", "deck", "hull", "wall", "vent", "pipe", "catwalk", "stairs", "door", "wall_light", "crate",
              "energy_cell"],
}
RIGGED = {"platformer": {"hero": "humanoid", "slime": "blob"}, "topdown": {"hero": "topdown", "slime": "blob"},
          "isometric": {"hero": "topdown", "slime": "blob"}, "scifi": {"mech": "mech", "blob": "blob"}}
CONTRACT_KEYS = {"project_root", "template", "palette", "assets", "skipped", "next"}


def _png_hashes(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*.png"))}


def _history(root: Path) -> list[dict]:
    path = root / ".mode8" / "history.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class StarterTemplatesTest(unittest.TestCase):
    """Every template scaffolded twice (the suite's shared scaffold and one more, separately named)."""

    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory(prefix="mode8_starters_")
        base = Path(cls._td.name)
        shared = shared_starters()["reports"]  # run "a": the suite's one scaffold of each template
        cls.runs: dict[str, tuple[dict, dict]] = {}
        for t in TEMPLATES:
            b = scaffold_project(base / "b" / t, t, name=f"{t}_b")
            cls.runs[t] = (shared[t], b)

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def root(self, t: str) -> Path:
        return Path(self.runs[t][0]["project_root"])

    def test_templates_constant_and_catalog(self):
        self.assertEqual(TEMPLATES, ("platformer", "topdown", "isometric", "scifi"))
        cat = {c["template"]: c for c in describe_templates()}
        self.assertEqual(list(cat), list(TEMPLATES))
        for t in TEMPLATES:
            self.assertEqual(cat[t]["palette"], EXPECTED_PALETTES[t])
            self.assertEqual(cat[t]["assets"], EXPECTED_ASSETS[t] + UI_ASSETS)

    def test_report_shape(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                rep = self.runs[t][0]
                self.assertTrue(CONTRACT_KEYS <= set(rep), rep.keys())
                self.assertEqual(rep["template"], t)
                self.assertEqual(rep["palette"], EXPECTED_PALETTES[t])
                self.assertEqual(rep["assets"], EXPECTED_ASSETS[t] + UI_ASSETS)
                self.assertEqual(rep["skipped"], [])
                self.assertEqual(rep["reset"], [])
                self.assertEqual(rep["project_palette"], EXPECTED_PALETTES[t])
                self.assertEqual(rep["warnings"], [])
                self.assertTrue(Path(rep["project_root"]).is_absolute())
                self.assertEqual(rep["lint"], {"pass": True, "checked": len(rep["assets"]), "failed": []})
                json.dumps(rep)  # JSON-friendly

    def test_config_and_local_palette(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                root = self.root(t)
                cfg = tomllib.loads((root / "mode8.toml").read_text(encoding="utf-8"))
                self.assertEqual(cfg["default_palette"], EXPECTED_PALETTES[t])
                self.assertEqual(cfg["name"], t)
                cfg_b = tomllib.loads((Path(self.runs[t][1]["project_root"]) / "mode8.toml").read_text(encoding="utf-8"))
                self.assertEqual(cfg_b["name"], f"{t}_b")
                local = root / "palettes" / f"{EXPECTED_PALETTES[t]}.gpl"
                self.assertTrue(local.is_file())
                self.assertEqual(Path(self.runs[t][0]["palette_path"]), local)

    def test_every_master_lints_clean_against_template_palette(self):
        for t in TEMPLATES:
            root = self.root(t)
            pal = str(root / "palettes" / f"{EXPECTED_PALETTES[t]}.gpl")
            for name in self.runs[t][0]["assets"]:
                with self.subTest(template=t, asset=name):
                    d = root / "assets" / name
                    rep = lint_sprite(str(d / "master.png"), palette=pal)
                    self.assertTrue(rep["pass"], rep["errors"])
                    for extra in sorted((d / "frames").glob("*.png")) + sorted(d.glob("draft.png")):
                        frep = lint_sprite(str(extra), palette=pal)
                        self.assertTrue(frep["pass"], (extra.name, frep["errors"]))

    def test_two_runs_identical_png_hashes(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                a, b = (Path(r["project_root"]) for r in self.runs[t])
                ha, hb = _png_hashes(a), _png_hashes(b)
                self.assertGreater(len(ha), len(self.runs[t][0]["assets"]))
                self.assertEqual(ha, hb)

    def test_every_asset_has_create_asset_journal_entry(self):
        for t in TEMPLATES:
            with self.subTest(template=t):
                root = self.root(t)
                created = {e["asset"]: e for e in _history(root) if e["op"] == "create_asset"}
                self.assertEqual(set(created), set(self.runs[t][0]["assets"]))
                for name, e in created.items():
                    self.assertEqual(e["actor"], "cli")
                    self.assertEqual(e["after_sha256"], _sha(root / "assets" / name / "master.png"))
                project = Mode8Project(root)
                for name in created:
                    self.assertTrue(project.can_undo(name))

    def test_export_sprites_succeeds_on_every_asset(self):
        with tempfile.TemporaryDirectory(prefix="mode8_starters_export_") as out:
            for t in TEMPLATES:
                root = self.root(t)
                for name in self.runs[t][0]["assets"]:
                    with self.subTest(template=t, asset=name):
                        d = root / "assets" / name
                        frames = d / "frames"
                        src = str(frames) if frames.is_dir() else str(d / "master.png")
                        anims = (json.loads((d / "master.m8.json").read_text()).get("frames") or {}).get("animations")
                        odir = Path(out) / t / name
                        rep = export_sprites(src, str(odir), name=name, animations=anims or None)
                        self.assertTrue((odir / f"{name}_atlas.png").is_file())
                        self.assertTrue((odir / f"{name}.tres").is_file())
                        self.assertTrue(rep["frames"])

    def test_character_assets_are_curated_masters_with_their_blockout(self):
        """D1: a hero or enemy is the shipped curated master; its blockout stays the draft (`gen --draft`)."""
        for t in TEMPLATES:
            root = self.root(t)
            project = Mode8Project(root)
            for name in EXPECTED_ASSETS[t]:
                info = project.get_asset(name)
                sc = info["sidecar"]
                with self.subTest(template=t, asset=name):
                    self.assertEqual(sc["starter"], t)
                    # scifi: the back wall and its vents use a same-color ramp variant of the palette
                    self.assertTrue(sc["palette"].startswith(EXPECTED_PALETTES[t]), sc["palette"])
                    if sc.get("archetype"):
                        self.assertTrue(info["has_draft"])
                        self.assertEqual(sc["draft"], "draft.png")
                        entry = next(e for e in starters.starter_art_manifest()["assets"]
                                     if e["id"] == sc["starter_art"])
                        self.assertEqual((entry["template"], entry["starter_asset"], entry["archetype"]),
                                         (t, name, sc["archetype"]))
                        art = starters.STARTER_ART_DIR / entry["id"]
                        for f in ("master.png", "draft.png"):
                            with Image.open(art / f) as a, Image.open(root / "assets" / name / f) as b:
                                self.assertEqual(a.convert("RGBA").tobytes(), b.convert("RGBA").tobytes(), f)
                        self.assertEqual(sc["seed"], entry["chosen_seed"])
                    else:
                        self.assertIn("tile_kind", sc)
                        self.assertFalse(info["has_draft"])
        # The stairs are the side-view stair_step kind (one 32 px unit that stacks into a staircase).
        stairs = Mode8Project(self.root("platformer")).get_asset("stairs")["sidecar"]
        self.assertEqual(stairs["tile_kind"], "stair_step")
        self.assertEqual(stairs["tile_size"], [32, 32])
        self.assertEqual(Mode8Project(self.root("scifi")).get_asset("stairs")["sidecar"]["tile_kind"], "scifi_stair")

    def test_starter_art_is_mit_package_data_with_its_recipe(self):
        doc = starters.starter_art_manifest()
        self.assertEqual(doc["license"], "MIT")
        self.assertIn("MIT License", (starters.STARTER_ART_DIR / "LICENSE").read_text(encoding="utf-8"))
        for e in doc["assets"]:
            with self.subTest(id=e["id"]):
                self.assertEqual(e["status"], "shipped")
                self.assertLessEqual(e["candidates"], 4)  # D3
                self.assertTrue(e["prompt"] and isinstance(e["seed"], int) and e["tries"])
                self.assertEqual(e["tries"][-1]["result"], "shipped")
                d = starters.STARTER_ART_DIR / e["id"]
                rep = json.loads((d / "report.json").read_text(encoding="utf-8"))
                self.assertEqual((rep["prompt"], rep["seed"], rep["chosen_seed"]),
                                 (e["prompt"], e["seed"], e["chosen_seed"]))
                self.assertEqual(rep["passes"], 2)  # the round-2 default two-pass pipeline
                self.assertEqual(len(rep["candidates"]), e["candidates"])
                self.assertNotIn("/home/", json.dumps(rep))  # no machine paths in package data
                with Image.open(d / "master.png") as im:
                    self.assertEqual(list(im.size), e["size"])
                    a = np.asarray(im.convert("RGBA"))
                self.assertEqual(set(np.unique(a[..., 3]).tolist()) - {0, 255}, set())  # P9 binary alpha
                pal = {tuple(int(v) for v in c)
                       for c in starters.palette_colors(starters.resolve_palette(e["palette"]))}
                cols = {tuple(int(v) for v in c) for c in np.unique(a[a[..., 3] > 0][:, :3], axis=0)}
                self.assertEqual(cols - pal, set())
                self.assertTrue((d / "candidates.png").is_file())

    def test_rigged_assets_have_fresh_frames(self):
        for t in TEMPLATES:
            project = Mode8Project(self.root(t))
            for name, rig in RIGGED[t].items():
                with self.subTest(template=t, asset=name):
                    info = project.get_asset(name)
                    self.assertGreaterEqual(len(info["frames"]), 6)
                    self.assertIn("idle", info["frames"])
                    self.assertIn("idle_1", info["frames"])  # a breathing idle (T2-3)
                    self.assertFalse(info["stale"])
                    fr = info["sidecar"]["frames"]
                    self.assertEqual(fr["rig"], rig)
                    self.assertTrue(fr["animations"])
                    self.assertEqual(set(fr["rig_sha256"]), set(info["frames"]))
        project = Mode8Project(self.root("platformer"))
        self.assertIn("hop_3", project.get_asset("slime")["frames"])  # the blob rig: squash, stretch, hop
        self.assertEqual(project.get_asset("torch")["frames"], ["flicker_0", "flicker_1"])
        self.assertEqual(Mode8Project(self.root("topdown")).get_asset("water")["frames"], ["flow_0", "flow_1"])

    def test_ui_assets_and_kit_and_font(self):
        styles = {"platformer": "bevel", "topdown": "rounded", "isometric": "flat", "scifi": "scifi"}
        for t in TEMPLATES:
            with self.subTest(template=t):
                root = self.root(t)
                rep = self.runs[t][0]
                pal = str(root / "palettes" / f"{EXPECTED_PALETTES[t]}.gpl")
                project = Mode8Project(root)
                for name in UI_ASSETS:
                    sc = project.get_asset(name)["sidecar"]
                    self.assertEqual(sc["ui"]["kind"], name[3:])
                    self.assertEqual(sc["ui"]["style"], styles[t])
                    self.assertEqual(set(sc["ui"]["margins"]), {"left", "top", "right", "bottom"})
                self.assertEqual(project.get_asset("ui_button")["frames"],
                                 sorted(["normal", "hover", "pressed", "disabled"]))
                self.assertEqual(project.get_asset("ui_health_bar")["frames"], ["fill", "frame"])

                kit = root / "godot" / "art" / "ui"
                self.assertTrue(rep["outputs"]["ui_kit"]["written"])
                manifest = json.loads((kit / "ui_ui.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["style"], styles[t])
                self.assertTrue((kit / "ui_theme.tres").is_file())
                self.assertIn('path="ui_panel.png"', (kit / "ui_panel_stylebox.tres").read_text())  # relative
                self.assertIn('path="../font/font.fnt"', (kit / "ui_theme.tres").read_text())  # the outlined font
                for f in rep["outputs"]["ui_kit"]["files"]:
                    self.assertTrue((root / f).is_file(), f)
                for png in kit.glob("*.png"):
                    self.assertTrue(lint_sprite(str(png), palette=pal)["pass"], png.name)

                font = root / "godot" / "art" / "font"
                self.assertTrue(rep["outputs"]["font"]["written"])
                for fname in ("font.png", "font.fnt", "font_font.json"):
                    self.assertTrue((font / fname).is_file(), fname)
                self.assertIn("file=\"font.png\"", (font / "font.fnt").read_text())
                with Image.open(font / "font.png") as im:
                    frep = lint_image(im, palette=pal)
                self.assertTrue(frep["pass"], frep["errors"])

    def test_next_contains_runnable_mode8_commands(self):
        import os

        from mode8 import cli

        parser = cli._build_parser()
        with tempfile.TemporaryDirectory(prefix="mode8_starters_next_") as td:
            cwd = os.getcwd()
            os.chdir(td)
            try:
                for t in TEMPLATES:
                    rep = shared_starters()["reports"][t]  # made with cwd = its parent: `next` starts `cd <t>`
                    copy_project(t, Path(td) / t)  # the export below rewrites files: run it in a copy
                    cmds = rep["next"]
                    self.assertEqual(cmds[0], f"cd {t}")  # relative to where init ran
                    subs = []
                    os.chdir(Path(td) / t)
                    for cmd in cmds[1:]:
                        with self.subTest(template=t, cmd=cmd):
                            argv = shlex.split(cmd)
                            if argv[0] != "mode8":
                                self.assertEqual(argv, ["godot", "-e", "--path", "godot"])
                                continue
                            args = parser.parse_args(argv[1:])  # SystemExit on an invalid command
                            subs.append(args.cmd)
                            if args.cmd == "export":
                                buf = io.StringIO()
                                with contextlib.redirect_stdout(buf):
                                    rc = cli.main(argv[1:])
                                self.assertEqual(rc, 0, buf.getvalue())
                                lead = argv[2]  # `mode8 export <asset>` writes the project's Godot art
                                self.assertTrue(Path("godot", "art", lead, f"{lead}.tscn").is_file())
                    os.chdir(td)
                    self.assertEqual(subs[:2], ["studio", "export"])
                    self.assertIn("gen", subs)
            finally:
                os.chdir(cwd)


class StarterSkipForceTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="mode8_starters_skip_")
        self.root = Path(self._td.name) / "proj"

    def tearDown(self):
        self._td.cleanup()

    def test_unknown_template_raises_before_touching_disk(self):
        for bad in ("rpg", "", None, "Platformer"):
            with self.subTest(template=bad):
                with self.assertRaises(ValueError):
                    scaffold_project(self.root, bad)
        self.assertFalse(self.root.exists())

    def test_bad_actor_raises(self):
        with self.assertRaises(ValueError):
            scaffold_project(self.root, "scifi", actor="robot")

    def test_existing_assets_skipped_then_force_resets(self):
        from mode8.project import init_project

        init_project(self.root, name="mine", default_palette="nes_crimson_hero")
        project = Mode8Project(self.root)
        mine = Image.new("RGBA", (32, 32), (200, 32, 16, 255))
        project.create_asset("wall", master=mine, palette="nes_crimson_hero", actor="human")
        user_sha = _sha(self.root / "assets" / "wall" / "master.png")

        rep = scaffold_project(self.root, "platformer")
        self.assertEqual(rep["skipped"], ["wall"])
        self.assertNotIn("wall", rep["assets"])
        self.assertEqual(_sha(self.root / "assets" / "wall" / "master.png"), user_sha)
        cfg = tomllib.loads((self.root / "mode8.toml").read_text(encoding="utf-8"))
        self.assertEqual((cfg["name"], cfg["default_palette"]), ("mine", "nes_crimson_hero"))  # config kept

        # A second run creates nothing and journals nothing; kit + font are left alone too.
        n_entries = len(_history(self.root))
        hashes = _png_hashes(self.root)
        again = scaffold_project(self.root, "platformer")
        self.assertEqual(again["assets"], [])
        self.assertEqual(again["skipped"], EXPECTED_ASSETS["platformer"] + UI_ASSETS)
        self.assertFalse(again["outputs"]["ui_kit"]["written"])
        self.assertFalse(again["outputs"]["font"]["written"])
        self.assertEqual(len(_history(self.root)), n_entries)
        self.assertEqual(_png_hashes(self.root), hashes)

        # Make the hero layered + overridden to check force drops that state in one journal entry.
        project.init_layers("hero")
        with Image.open(self.root / "assets" / "hero" / "frames" / "idle.png") as rig_idle:
            rig_idle = rig_idle.convert("RGBA")
        project.save_override("hero", "idle", Image.new("RGBA", rig_idle.size, (255, 255, 255, 255)), rig_idle)
        self.assertTrue(project.get_asset("hero")["overrides"])

        forced = scaffold_project(self.root, "platformer", force=True)
        self.assertEqual(forced["skipped"], [])
        self.assertEqual(forced["assets"], EXPECTED_ASSETS["platformer"] + UI_ASSETS)
        self.assertEqual(forced["reset"], forced["assets"])
        self.assertTrue(forced["outputs"]["ui_kit"]["written"])
        self.assertTrue(forced["outputs"]["font"]["written"])
        self.assertTrue(forced["lint"]["pass"])
        hero = project.get_asset("hero")
        self.assertIsNone(hero["layers"])
        self.assertEqual(hero["overrides"], [])
        self.assertFalse(hero["stale"])

        # Forced results equal a clean scaffold, byte for byte.
        clean = Path(self._td.name) / "clean"
        scaffold_project(clean, "platformer")
        clean_h = _png_hashes(clean)
        forced_h = _png_hashes(self.root)
        for rel, sha in clean_h.items():
            if rel.startswith(("assets/", "godot/")) or rel == "preview.png":
                self.assertEqual(forced_h.get(rel), sha, rel)
        self.assertNotEqual(_sha(self.root / "assets" / "wall" / "master.png"), user_sha)
        sc = project.get_asset("wall")["sidecar"]
        self.assertEqual((sc["palette"], sc["starter"], sc["tile_kind"]),
                         ("nes_master_gothic", "platformer", "wall_back"))

        resets = [e for e in _history(self.root) if e["op"] == "starter_reset"]
        self.assertEqual({e["asset"] for e in resets}, set(forced["assets"]))
        # The reset is one undoable entry: undo restores the user's own wall master.
        project.undo("wall")
        self.assertEqual(_sha(self.root / "assets" / "wall" / "master.png"), user_sha)

    def test_palette_mismatch_with_existing_config_is_reported(self):
        from mode8.project import init_project

        init_project(self.root, name="mine", default_palette="nes_crimson_hero")
        rep = scaffold_project(self.root, "scifi")
        # `palette` is what the assets / kit / font were generated from; the config keeps its own.
        self.assertEqual(rep["palette"], "cyberpunk_neon")
        self.assertEqual(Path(rep["palette_path"]).name, "cyberpunk_neon.gpl")
        self.assertEqual(rep["project_palette"], "nes_crimson_hero")
        cfg = tomllib.loads((self.root / "mode8.toml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["default_palette"], "nes_crimson_hero")
        self.assertEqual(len(rep["warnings"]), 1)
        w = rep["warnings"][0]
        self.assertEqual(w["code"], "palette_mismatch")
        self.assertEqual((w["project_palette"], w["template_palette"]), ("nes_crimson_hero", "cyberpunk_neon"))
        self.assertEqual(w["assets"], rep["assets"])
        self.assertIn("nes_crimson_hero", w["message"])
        project = Mode8Project(self.root)
        for asset in rep["assets"]:
            # the dimmed back wall and vents record their same-color ramp variant (cyberpunk_neon_dim)
            self.assertTrue(project.get_asset(asset)["sidecar"]["palette"].startswith("cyberpunk_neon"), asset)
            with Image.open(self.root / "assets" / asset / "master.png") as im:
                self.assertTrue(lint_image(im.convert("RGBA"), palette=rep["palette_path"])["pass"], asset)
        json.dumps(rep)
        # Matching palettes: no warning.
        same = Path(self._td.name) / "same"
        init_project(same, name="same", default_palette="cyberpunk_neon")
        self.assertEqual(scaffold_project(same, "scifi")["warnings"], [])

    def test_starters_actor_is_journaled(self):
        scaffold_project(self.root, "isometric", actor="agent")
        entries = [e for e in _history(self.root) if e["op"] == "create_asset"]
        self.assertTrue(entries)
        self.assertEqual({e["actor"] for e in entries}, {"agent"})

    def test_public_api(self):
        self.assertTrue(callable(starters.scaffold_project))
        self.assertIn("scaffold_project", starters.__all__)
        self.assertIn("TEMPLATES", starters.__all__)


if __name__ == "__main__":
    unittest.main()
