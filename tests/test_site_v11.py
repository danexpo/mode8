"""The website's build tools (site/tools): media manifest, placeholders, site gate, hero scene.

None of these tests run the `mode8` CLI or touch a GPU. The Godot test is skipped when Godot is
not installed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "site" / "tools"
HERO = TOOLS / "hero_scene"
sys.path.insert(0, str(TOOLS))
if not (TOOLS / "media.py").is_file():  # site/ is not shipped in the sdist
    raise unittest.SkipTest("site/tools is not available (sdist)")

import media  # noqa: E402  (site/tools/media.py)

PALETTE = ["#101834", "#2f2d44", "#4a4e67", "#6b748b", "#939fb1", "#ced9e5", "#c22823", "#fff1cc"]


class TestMediaManifest(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((TOOLS / "media_manifest.json").read_text())

    def test_every_generated_asset_can_be_regenerated(self):
        for asset in self.doc["assets"]:
            with self.subTest(asset=asset["id"]):
                for key in ("prompt", "seed", "preset", "size", "palette", "art_type", "family", "candidates", "out"):
                    self.assertIn(key, asset)
                self.assertIn(asset["family"], self.doc["gpu"]["order"])
                self.assertLessEqual(asset["candidates"], self.doc["gpu"]["max_candidates"])
                if asset["preset"] == "kleinedit":
                    self.assertEqual(asset["draft"]["size"], asset["size"], "a blockout is drawn at the sprite's size")
                if asset["palette"] == "auto":
                    self.assertIn("colors", asset)

    def test_ids_and_seeds_are_unique(self):
        ids = [e["id"] for e in self.doc["assets"] + self.doc["derived"]]
        self.assertEqual(len(ids), len(set(ids)))
        seeds = [a["seed"] for a in self.doc["assets"]]
        self.assertEqual(len(seeds), len(set(seeds)))

    def test_gpu_plan_fits_the_budget_and_groups_model_families(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = media.Media(Path(tmp), {}).gen_plan()
        self.assertLessEqual(sum(a["candidates"] for a in plan), self.doc["gpu"]["budget_runs"])
        families = [a["family"] for a in plan]
        self.assertEqual(families, sorted(families, key=self.doc["gpu"]["order"].index),
                         "Klein and Z-Image jobs must never interleave")

    def test_color_budgets_follow_the_quality_bar(self):
        limit = {"sprite": 16, "topdown": 16, "isometric": 16, "icon": 16, "tile": 16, "portrait": 32, "scene": 48}
        for asset in self.doc["assets"]:
            with self.subTest(asset=asset["id"]):
                self.assertLessEqual(asset.get("colors", asset.get("max_colors", 0)), limit[asset["art_type"]])
                self.assertGreater(asset.get("colors", asset.get("max_colors", 0)), 0)


class TestCommittedMedia(unittest.TestCase):
    """What wave B committed: every ready asset has its file, its candidates and a report without local paths."""

    def setUp(self):
        self.doc = json.loads((TOOLS / "media_manifest.json").read_text())
        self.ready = [a for a in self.doc["assets"] if a["status"] == "ready"]

    def test_nothing_is_a_placeholder_and_every_drop_says_why(self):
        left = [e["id"] for e in self.doc["assets"] + self.doc["derived"] if e["status"] == "placeholder"]
        self.assertEqual(left, [])
        for gone in self.doc["dropped"]:
            self.assertGreater(len(gone["reason"]), 40, gone["id"])
            self.assertNotIn(gone["id"], [a["id"] for a in self.doc["assets"]])

    def test_ready_assets_have_file_candidates_and_report(self):
        from PIL import Image
        self.assertGreaterEqual(len(self.ready), 15)
        for asset in self.ready:
            with self.subTest(asset=asset["id"]):
                out = TOOLS / "media" / asset["out"]
                with Image.open(out) as im:
                    self.assertEqual(list(im.size), asset["size"])
                report = json.loads((TOOLS / "media" / f"{asset['id']}.report.json").read_text())
                self.assertEqual(report["seed"], asset["seed"])
                self.assertEqual(report["kept"], asset["kept"])
                kept = next(c for c in report["candidates"] if c["index"] == report["kept"])
                self.assertTrue(kept["pass"], "the kept candidate passes the gate")
                cand = TOOLS / "media" / f"{asset['id']}.cands" / f"cand_{report['kept']}.png"
                self.assertEqual(cand.read_bytes(), out.read_bytes(), "the published file is the kept candidate")
                self.assertEqual(len(list(cand.parent.glob("cand_*.png"))), len(report["candidates"]))
                self.assertFalse(list(cand.parent.glob("raw_*")), "raw renders are not committed")
                text = json.dumps(report)
                for private in ("/home/", "/tmp/", str(ROOT)):
                    self.assertNotIn(private, text)

    def test_media_reads_the_kept_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = media.Media(Path(tmp), {})
            for asset in self.ready[:4]:
                cands, kept = m.candidates(asset["id"])
                self.assertEqual(kept, asset["kept"])
                self.assertEqual(len(cands), asset["candidates"])


class TestVignette(unittest.TestCase):
    def setUp(self):
        import vignette
        self.v = vignette

    def test_map_is_a_rectangle_of_known_terrain_and_matches_the_manifest(self):
        doc = json.loads((TOOLS / "media_manifest.json").read_text())
        entry = next(e for e in doc["derived"] if e["id"] == "terrain_vignette")
        self.assertEqual(list(self.v.SIZE), entry["size"])
        self.assertEqual({len(row) for row in self.v.MAP}, {len(self.v.MAP[0])})
        self.assertLessEqual(set("".join(self.v.MAP)), set(self.v.LEGEND) | {"."})
        for kind in set(self.v.LEGEND.values()) | {self.v.BASE}:
            self.assertIn(f"terrain_{kind}", [e["id"] for e in doc["derived"]])

    def test_props_stand_on_the_map_and_never_in_the_water(self):
        t = self.v.TILE
        for kind, cx, bottom in self.v.PROPS:
            with self.subTest(prop=(kind, cx, bottom)):
                self.assertTrue(0 <= cx < self.v.SIZE[0] and 0 < bottom <= self.v.SIZE[1])
                cell = self.v.MAP[min((bottom - 1) // t, len(self.v.MAP) - 1)][cx // t]
                self.assertNotEqual(self.v.LEGEND.get(cell), "water")

    def test_paint_places_tiles_by_their_neighbours(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            Image.new("RGBA", (16, 16), (0, 200, 0, 255)).save(tmp / "g.png")
            autos = {}
            for n, kind in enumerate(set(self.v.LEGEND.values())):
                d = tmp / kind
                d.mkdir()
                sheet = Image.new("RGBA", (32, 16), (0, 0, 0, 255))
                sheet.paste((255, 255, 255, 255), (16, 0, 32, 16))             # cell (1, 0) = interior, (0, 0) = any edge
                sheet.save(d / f"{kind}_autotile.png")
                bits = {"n": 1, "ne": 2, "e": 4, "se": 8, "s": 16, "sw": 32, "w": 64, "nw": 128}
                table = {str(m): ([1, 0] if m == 255 else [0, 0]) for m in range(256)}
                (d / f"{kind}_autotile.json").write_text(json.dumps({"image": f"{kind}_autotile.png", "bits": bits, "mask_to_tile": table}))
                autos[kind] = d
            Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(tmp / "p.png")
            out = self.v.paint([tmp / "g.png"], autos, {k: tmp / "p.png" for k in self.v.prop_kinds()})
        self.assertEqual(out.size, self.v.SIZE)
        t = self.v.TILE
        rows = self.v.MAP
        seen = {"edge": 0, "interior": 0}
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch not in self.v.LEGEND:
                    continue
                inside = all(rows[min(max(y + dy, 0), len(rows) - 1)][min(max(x + dx, 0), len(row) - 1)] == ch
                             for dy in (-1, 0, 1) for dx in (-1, 0, 1))
                px = out.getpixel((x * t + 8, y * t + 8))[:3]
                if px == (255, 0, 0):
                    continue                                                    # a prop stands here
                self.assertEqual(px, (255, 255, 255) if inside else (0, 0, 0), (x, y))
                seen["interior" if inside else "edge"] += 1
        self.assertGreater(seen["edge"], 20)
        self.assertGreater(seen["interior"], 10)


class TestWalkCycle(unittest.TestCase):
    def test_stride_is_measured_on_the_frames_with_two_feet_down(self):
        from PIL import Image
        import make_showcase
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            def frame(name, feet):
                im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
                im.paste((90, 90, 90, 255), (12, 4, 20, 24))                     # body
                for x, lifted in feet:
                    im.paste((30, 30, 30, 255), (x, 24, x + 4, 31 if lifted else 32))
                im.save(tmp / f"hero_walk_{name}.png")
            frame(0, [(6, False), (22, False)])      # feet 16 px apart
            frame(1, [(14, False), (16, True)])      # passing: one foot down
            frame(2, [(8, False), (20, False)])      # 12 px apart
            frame(3, [(14, True), (16, False)])
            self.assertEqual(make_showcase.walk_cycle(tmp, "hero"), {"frames": 4, "cycle_px": 28.0})


class TestPlaceholders(unittest.TestCase):
    def test_placeholder_keeps_the_size_and_only_uses_palette_colors(self):
        im = media.draw_placeholder((64, 72), PALETTE, ink=(40, 70), note="knight")
        self.assertEqual(im.size, (64, 72))
        raw = im.tobytes()
        pixels = {raw[i:i + 4] for i in range(0, len(raw), 4)}
        colors = {tuple(px[:3]) for px in pixels if px[3]}
        self.assertTrue(colors <= {media.hex_rgb(c) for c in PALETTE})
        self.assertEqual({px[3] for px in pixels}, {0, 255}, "binary alpha")
        self.assertGreaterEqual(len(colors), 4, "enough tones for a palette swap to show")

    def test_placeholder_stands_on_the_bottom_row(self):
        im = media.draw_placeholder((64, 72), PALETTE, ink=(40, 70))
        alpha = im.getchannel("A")
        self.assertEqual(alpha.getbbox(), (12, 2, 52, 72))

    def test_placeholder_says_temp(self):
        plain = media.draw_placeholder((32, 32), PALETTE, opaque=True, label="")
        marked = media.draw_placeholder((32, 32), PALETTE, opaque=True, label="TEMP")
        self.assertNotEqual(plain.tobytes(), marked.tobytes())

    def test_media_hands_out_placeholders_until_an_asset_is_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = json.loads((TOOLS / "media_manifest.json").read_text())
            doc["assets"][0]["status"] = "placeholder"            # as it was before its art was generated
            (Path(tmp) / "manifest.json").write_text(json.dumps(doc))
            m = media.Media(Path(tmp) / "scratch", {"nes_master_gothic": PALETTE}, manifest=Path(tmp) / "manifest.json")
            first = m.doc["assets"][0]
            path = m.path(first["id"])
            self.assertTrue(m.is_placeholder(first["id"]))
            self.assertTrue(path.is_file())
            self.assertTrue(str(path).startswith(tmp), "placeholders are never written into the repository")
            cands, chosen = m.candidates(first["id"])
            self.assertEqual(len(cands), first["candidates"])
            self.assertIsNone(chosen)


class TestSiteGate(unittest.TestCase):
    def run_check(self, *args):
        proc = subprocess.run([sys.executable, str(TOOLS / "check_site.py"), *args], capture_output=True, text=True)
        return proc.returncode, json.loads(proc.stdout)

    def test_site_is_consistent(self):
        code, report = self.run_check("--allow-placeholders")
        self.assertEqual(code, 0, report["errors"])

    def test_release_gate_refuses_placeholders(self):
        code, report = self.run_check()
        manifest = json.loads((TOOLS / "media_manifest.json").read_text())
        unfinished = [e for e in manifest["assets"] + manifest["derived"] if e["status"] == "placeholder"]
        self.assertEqual(code, 1 if unfinished or report["pending"] else 0)
        if unfinished:
            self.assertTrue(any("placeholder" in e for e in report["errors"]))

    def test_home_page_has_no_slider_over_the_art_and_no_register_joke(self):
        page = (ROOT / "site" / "index.html").read_text()
        for gone in ("data-compare-range", "compare-bar", "BGMODE", "Shipped anyway", "docs/images", "hero_demo"):
            self.assertNotIn(gone, page)
        self.assertIn("Runs on your GPU. No cloud, no credits.", page)
        self.assertIn('data-d2s-compare', page)

    def test_copy_blocks_are_marked_for_the_build_to_run(self):
        page = (ROOT / "site" / "index.html").read_text()
        wheres = re.findall(r'<div class="code"[^>]*\bdata-run="([^"]+)"', page)
        self.assertGreaterEqual(wheres.count("project"), 2)
        self.assertEqual(wheres.count("fresh"), 1)
        self.assertEqual(wheres.count("gpu"), 1)
        # every bash block that calls mode8 and can finish on its own is run by make_showcase.py
        unchecked = 0
        for m in re.finditer(r'<div class="code"([^>]*)>.*?<span class="lang">([^<]*)</span>.*?<pre><code>(.*?)</code></pre>', page, re.S):
            attrs, lang, text = m.groups()
            if lang.startswith("bash") and "mode8 " in text and "data-run" not in attrs:
                unchecked += 1
                self.assertIn("mode8 studio", text, "only the Studio server block may go unrun")
        self.assertLessEqual(unchecked, 1)


class TestManualScreenshots(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(TOOLS))
        import build_manual
        self.bm = build_manual

    def test_ui_screenshots_are_told_apart_from_pixel_art(self):
        self.assertTrue(self.bm.is_ui_screenshot("images/studio/studio-workbench.png"))
        self.assertTrue(self.bm.is_ui_screenshot("images/guides/screenshot-export.png"))
        self.assertFalse(self.bm.is_ui_screenshot("images/ui-kits/ui-kit-sheet.png"))
        self.assertFalse(self.bm.is_ui_screenshot("images/animation/hero-walk.gif"))

    def test_built_studio_guide_scales_its_screenshots(self):
        # round 2 (T11-3): the Studio page moved to make/studio.html (guides/studio.html is a redirect stub)
        page = ROOT / "site" / "manual" / "make" / "studio.html"
        if not page.is_file():
            self.skipTest("the manual has not been built")
        html = page.read_text()
        shots = re.findall(r'<figure class="shot (ui|pending)"(?: data-manifest="([^"]+)")?>(.*?)</figure>', html, re.S)
        studio = [(kind, rel, body) for kind, rel, body in shots
                  if kind == "ui" or self.bm.is_ui_screenshot(rel)]
        self.assertTrue(studio, "the Studio page shows its screenshots")
        for kind, rel, body in studio:
            if kind == "ui":  # a made screenshot: scaled to the column, with a full-size zoom link
                self.assertIn('<a class="zoom"', body)
                self.assertIn('class="ui-shot"', body)
            else:  # wave B makes the images; until then a pending frame no wider than the column (820 px)
                width = int(re.search(r"width:(\d+)px", body).group(1))
                self.assertLessEqual(width, 820, rel)
        self.assertNotIn('class="pixel-shot" src="../images/studio/', html)
        css = (ROOT / "site" / "assets" / "css" / "manual.css").read_text()
        self.assertRegex(css, r"img\.ui-shot \{[^}]*max-width: 100%")


@unittest.skipUnless(shutil.which("godot"), "Godot is not installed")
class TestHeroScene(unittest.TestCase):
    """The hero scene must pass the composed-scene rules by test, and the test must be able to fail."""

    @classmethod
    def setUpClass(cls):
        if not (HERO / "assets" / "manifest.json").is_file():
            raise unittest.SkipTest("hero_scene/assets has not been built (make_showcase.py --hero)")
        cls.home = tempfile.mkdtemp(prefix="mode8-godot-home-")
        cls.env = {"HOME": cls.home, "XDG_DATA_HOME": cls.home + "/data", "XDG_CONFIG_HOME": cls.home + "/config",
                   "XDG_CACHE_HOME": cls.home + "/cache", "PATH": __import__("os").environ["PATH"]}
        subprocess.run(["godot", "--headless", "--path", str(HERO), "--import"], capture_output=True, env=cls.env, timeout=300)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def check(self, *args):
        proc = subprocess.run(["godot", "--headless", "--path", str(HERO), "res://scenes/hero.tscn", "--", "--check", *args],
                              capture_output=True, text=True, env=self.env, timeout=300)
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("CHECK_JSON ")), None)
        self.assertIsNotNone(line, proc.stdout[-2000:] + proc.stderr[-2000:])
        return proc.returncode, json.loads(line[len("CHECK_JSON "):])

    def test_scene_is_coherent(self):
        code, report = self.check()
        self.assertEqual(code, 0, {k: v for k, v in report["results"].items() if v})
        # round 2 (T12-2): + "S1 brackets" (a wall fixture's plate sits on a wall cell), "S4 outline" (one outline policy)
        self.assertEqual(sorted(report["results"]), ["A2 stride", "S1 brackets", "S1 fixtures", "S1 support",
                                                     "S2 clearance", "S2 overlap", "S2 stairs", "S3 depth", "S4 grid",
                                                     "S4 outline", "S4 palette", "S5 real"])

    def test_check_catches_the_old_hero_mistakes(self):
        code, report = self.check("--layout=res://scene_broken.json")
        self.assertEqual(code, 1)
        failed = {rule: msgs for rule, msgs in report["results"].items() if msgs}
        self.assertTrue(any(m.startswith("slime floats") for m in failed["S1 support"]), failed)   # 8 px of air
        self.assertTrue(any("in the open" in m for m in failed["S1 fixtures"]), failed)      # the torch
        self.assertTrue(any("wolf" in m for m in failed["S2 overlap"]), failed)              # legs in the wall
        self.assertIn("S2 stairs", failed)                                                   # stairs to nowhere
        self.assertTrue(any("the feet slide" in m for m in failed["A2 stride"]), failed)     # faster than the walk

    def test_strict_mode_refuses_placeholder_art(self):
        placeholders = json.loads((HERO / "assets" / "manifest.json").read_text())["placeholders"]
        code, report = self.check("--strict")
        self.assertEqual(code, 1 if placeholders else 0)
        if placeholders:
            self.assertTrue(any("placeholder" in m for m in report["results"]["S5 real"]))


if __name__ == "__main__":
    unittest.main()
