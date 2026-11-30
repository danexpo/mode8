"""Round 2 of the website's build tools (site/tools): the media rule, the wave-B plan, the painted
terrain samples, the human transcripts on the home page and the hero scene's new rules.

None of these tests run the `mode8` CLI or touch a GPU. The Godot tests are skipped when Godot is
not installed or the hero assets have not been built.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
TOOLS = SITE / "tools"
HERO = TOOLS / "hero_scene"
sys.path.insert(0, str(TOOLS))
if not (TOOLS / "media.py").is_file():  # site/ is not shipped in the sdist
    raise unittest.SkipTest("site/tools is not available (sdist)")

import media  # noqa: E402  (site/tools/media.py)
import vignette  # noqa: E402  (site/tools/vignette.py)

RULE = {"tries": 1, "max_candidates": 4}
ALLOWED_FLAGS = {"--art-type", "--draft", "--palette", "--size", "--seed", "--n", "--keep-candidates", "--out"}


def showcase_data() -> dict:
    text = (SITE / "assets" / "js" / "showcase-data.js").read_text(encoding="utf-8")
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


class TestMediaRule(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((TOOLS / "media_manifest.json").read_text())

    def test_manifest_states_the_rule(self):
        rule = self.doc["rule"]
        self.assertEqual(rule["tries"], 1)
        self.assertLessEqual(rule["max_candidates"], 4)
        self.assertEqual(set(rule["flags"]), ALLOWED_FLAGS)

    def test_a_run_of_one_try_and_default_flags_meets_it(self):
        asset = {"candidates": 4, "run": {"tries": 1, "candidates": 4, "flags": []}}
        self.assertEqual(media.rule_breaks(asset, RULE), [])

    def test_more_tries_more_candidates_or_a_tuning_flag_break_it(self):
        self.assertTrue(media.rule_breaks({"candidates": 4}, RULE), "a run that was not recorded")
        for run in ({"tries": 4, "candidates": 4, "flags": []}, {"tries": 1, "candidates": 8, "flags": []},
                    {"tries": 1, "candidates": 4, "flags": ["--res 672"]}):
            with self.subTest(run=run):
                self.assertEqual(len(media.rule_breaks({"candidates": 4, "run": run}, RULE)), 1)

    def test_next_recipe_folds_in_and_null_removes_a_key(self):
        asset = {"id": "x", "size": [87, 87], "res": 672, "colors": 32, "next": {"size": [96, 96], "res": None}}
        self.assertEqual(media.recipe(asset), {"id": "x", "size": [96, 96], "colors": 32})

    def test_the_command_has_default_flags_only(self):
        for asset in self.doc["assets"]:
            if asset["status"] == "conditional":
                continue
            with self.subTest(asset=asset["id"]):
                plan = media.recipe(asset)
                self.assertFalse([k for k in media.TUNING_KEYS if k in plan], "the next run may not be tuned")
                argv = media.gen_argv(plan)
                self.assertEqual(argv[:2], ["mode8", "gen"])
                self.assertEqual(argv[2], plan["prompt"])
                self.assertLessEqual({a for a in argv[3:] if a.startswith("--")}, ALLOWED_FLAGS)
                self.assertLessEqual(int(argv[argv.index("--n") + 1]), self.doc["rule"]["max_candidates"])
                self.assertEqual("--draft" in argv, "draft" in plan)

    def test_every_asset_on_show_records_its_run(self):
        for asset in self.doc["assets"]:
            if asset["status"] != "ready":
                continue
            with self.subTest(asset=asset["id"]):
                self.assertIn("run", asset)
                self.assertEqual(asset["run"]["candidates"],
                                 len(list((TOOLS / "media" / f"{asset['id']}.cands").glob("cand_*.png"))))

    def test_wave_b_plan_is_one_run_per_asset_within_the_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = media.Media(Path(tmp), {})
            plan = m.gen_plan()
            waiting = [a["id"] for a in self.doc["assets"] if a["status"] == "ready" and m.pending(a["id"])]
        self.assertEqual(len({a["id"] for a in plan}), len(plan))
        self.assertLessEqual(set(waiting), {a["id"] for a in plan}, "every image that waits for a redraw is in the plan")
        self.assertLessEqual(sum(a["candidates"] for a in plan), self.doc["gpu"]["budget_runs"])

    def test_a_derived_image_waits_while_its_sources_do(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = media.Media(Path(tmp), {})
            if m.pending("knight"):
                self.assertIn("knight", m.pending("hero") or "")
                self.assertIn("hero", m.pending("og_card") or "")
            self.assertIsNone(m.pending("font"))

    def test_public_notes_carry_no_track_ids(self):
        for entry in self.doc["assets"] + self.doc["derived"]:
            self.assertIsNone(re.search(r"\bT\d+-\d+\b", entry.get("redo", "")), entry["id"])


class TestPage(unittest.TestCase):
    """What the home page shows, read from the committed page and its generated data."""

    @classmethod
    def setUpClass(cls):
        cls.html = (SITE / "index.html").read_text(encoding="utf-8")
        cls.data = showcase_data()

    def test_transcripts_carry_the_human_summary_and_the_report(self):
        shown = set(re.findall(r'data-term="([a-z_]+)"', self.html))
        self.assertTrue(shown)
        for key in shown:
            with self.subTest(term=key):
                t = self.data["terminal"][key]
                self.assertTrue(t["human"].strip())
                self.assertFalse(t["human"].lstrip().startswith("{"), "the human summary is not JSON")
                self.assertNotIn("\x1b[", t["human"])
                self.assertTrue(t["out"].lstrip().startswith("{"))

    def test_json_stays_open_only_in_the_scripting_section(self):
        ship = self.html[self.html.index('id="ship"'):]
        for m in re.finditer(r'<div class="term"[^>]*>', self.html):
            tag = m.group(0)
            if 'data-view="json"' in tag or 'data-view="both"' in tag:
                self.assertIn(tag, ship, "a transcript outside the scripting section shows JSON unfolded")

    def test_every_generated_image_has_its_whole_run_on_the_page(self):
        sheets = {i for group in re.findall(r'data-sheet="([^"]+)"', self.html) for i in group.split(",")}
        sheets |= set(re.findall(r'data-d2s-pick="([^"]+)"', self.html))
        manifest = json.loads((TOOLS / "media_manifest.json").read_text())
        for asset in manifest["assets"]:
            if asset["status"] != "ready":
                continue
            with self.subTest(asset=asset["id"]):
                run = self.data["runs"][asset["id"]]
                self.assertEqual(len(run["candidates"]), asset["run"]["candidates"])
                self.assertIn(asset["id"], sheets)
                self.assertTrue(run["command"].startswith("mode8 gen "))
                for name in run["candidates"]:
                    self.assertTrue((SITE / "assets" / "showcase" / name).is_file(), name)

    def test_terrain_sets_show_a_painted_sample(self):
        for entry in self.data["terrain"]["sets"]:
            with self.subTest(terrain=entry["name"]):
                self.assertEqual(entry["sample_size"], [len(vignette.SAMPLE[0]) * 16, len(vignette.SAMPLE) * 16])
                self.assertTrue((SITE / "assets" / "showcase" / entry["sample"]).is_file())

    def test_sample_map_shows_an_inner_corner_and_every_side(self):
        rows = vignette.SAMPLE
        self.assertEqual(len({len(r) for r in rows}), 1)
        self.assertNotIn("x", rows[0] + rows[-1] + "".join(r[0] + r[-1] for r in rows), "the patch does not touch the border")
        inner = any(rows[y][x] != "x" and rows[y - 1][x] == "x" and rows[y][x - 1] == "x" and rows[y - 1][x - 1] == "x"
                    for y in range(1, len(rows)) for x in range(1, len(rows[0])))
        self.assertTrue(inner, "the sample has no inner corner")

    def test_no_local_path_or_machine_name_in_the_data(self):
        text = (SITE / "assets" / "js" / "showcase-data.js").read_text(encoding="utf-8")
        for private in (str(ROOT), str(Path.home())):
            self.assertNotIn(private, text)


@unittest.skipUnless(shutil.which("godot"), "Godot is not installed")
class TestHeroSceneRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (HERO / "assets" / "manifest.json").is_file():
            raise unittest.SkipTest("hero_scene/assets has not been built (make_showcase.py --hero)")
        cls.home = tempfile.mkdtemp(prefix="mode8-godot-home-")
        cls.env = {"HOME": cls.home, "XDG_DATA_HOME": cls.home + "/data", "XDG_CONFIG_HOME": cls.home + "/config",
                   "XDG_CACHE_HOME": cls.home + "/cache", "PATH": os.environ["PATH"]}
        subprocess.run(["godot", "--headless", "--path", str(HERO), "--import"], capture_output=True, env=cls.env, timeout=300)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def check(self, *args):
        proc = subprocess.run(["godot", "--headless", "--path", str(HERO), "res://scenes/hero.tscn", "--", "--check", *args],
                              capture_output=True, text=True, env=self.env, timeout=300)
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("CHECK_JSON ")), None)
        self.assertIsNotNone(line, proc.stdout[-2000:] + proc.stderr[-2000:])
        return proc.returncode, json.loads(line[len("CHECK_JSON "):]), proc.stdout

    def test_the_scene_passes_apart_from_what_the_layout_lists_as_known(self):
        code, report, out = self.check()
        self.assertEqual(code, 0, {k: v for k, v in report["results"].items() if v})
        self.assertEqual(sorted(report["results"]), ["A2 stride", "S1 brackets", "S1 fixtures", "S1 support", "S2 clearance",
                                                     "S2 overlap", "S2 stairs", "S3 depth", "S4 grid", "S4 outline",
                                                     "S4 palette", "S5 real"])
        known = json.loads((HERO / "scene.json").read_text()).get("known", [])
        self.assertEqual(report["known_failures"] > 0, bool(known) and "KNOWN" in out)
        for rule, messages in report["results"].items():      # every failure is one the layout names
            for msg in messages:
                self.assertTrue(any(k["rule"] == rule and k["match"] in msg for k in known), (rule, msg))

    def test_strict_refuses_known_failures(self):
        code, report, _ = self.check()
        strict_code, strict, _ = self.check("--strict")
        failing = any(strict["results"].values())
        self.assertEqual(strict_code, 1 if failing else 0)
        self.assertEqual(strict["known_failures"], 0, "nothing is waved through in the release setting")

    def test_new_rules_catch_the_broken_layout(self):
        code, report, _ = self.check("--layout=res://scene_broken.json")
        self.assertEqual(code, 1)
        failed = {rule: msgs for rule, msgs in report["results"].items() if msgs}
        self.assertIn("S1 brackets", failed)                                              # a bracket bolted to nothing
        self.assertTrue(any("does not divide" in m for m in failed["A2 stride"]), failed)  # a timeline that breaks the loop

    def test_window_glass_is_see_through_and_the_sky_is_banded(self):
        scene = json.loads((HERO / "scene.json").read_text())
        self.assertGreaterEqual(len(scene["sky"]["bands"]), 2)
        tops = [band[1] for band in scene["sky"]["bands"]]
        self.assertEqual(tops, sorted(tops))
        self.assertEqual(tops[0], 0)
        palette = set(json.loads((HERO / "assets" / "manifest.json").read_text())["palette_colors"])
        for color, _ in scene["sky"]["bands"]:
            self.assertIn(color, palette, "the sky uses the scene palette")
        window = next(e for e in scene["legend"].values() if e.get("window"))
        self.assertIn(window["see_through"], palette)


if __name__ == "__main__":
    unittest.main()
