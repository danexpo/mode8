"""Round-2 manual tooling (T11): the transcript runner and the checks `build_manual.py --check` adds.

`docs/manual/_tools/transcripts.py` runs every command block of the manual and records its output in the page;
`site/tools/build_manual.py` renders transcripts that never scroll sideways, folds long outputs, keeps old URLs alive
with redirect pages, shows manifest images that are not made yet as marked frames, and checks every `mode8` command,
flag, choice and MCP tool name against `mode8 schema` and every page against the glossary.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "site" / "tools"
TRANSCRIPTS = ROOT / "docs" / "manual" / "_tools" / "transcripts.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestTranscriptRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = _load("m8_manual_transcripts", TRANSCRIPTS)

    def test_pretty_json_keeps_short_containers_on_one_line(self):
        doc = {"ok": True, "size": [64, 72], "frames": [f"frames/hero/hero_walk_{i}.png" for i in range(6)],
               "nested": {"a": {"b": [1, 2, 3]}}}
        text = self.t.pretty_json(doc, width=60)
        self.assertEqual(json.loads(text), doc)
        self.assertIn('"size": [64, 72]', text)
        self.assertTrue(all(len(line) <= 60 for line in text.splitlines()), text)
        self.assertIn('  "nested": {"a": {"b": [1, 2, 3]}}', text)

    def test_display_shows_the_sandbox_home_as_home_you_and_pretty_prints_reports(self):
        out = self.t.display('{"ok": true, "project_root": "/tmp/x/you/work/g"}\n', "/tmp/x/you")
        self.assertEqual(json.loads("\n".join(out))["project_root"], "/home/you/work/g")
        self.assertEqual(self.t.display("a\tb  \n\n", "/nowhere"), ["a       b"])

    def test_volatile_values_are_masked_only_for_comparison(self):
        a = ['entry 20261129T220857137031-b2c60dfc at 2026-11-29T22:08:57Z took 0.4 s', "sha 9ec722ff339fbf4f930fe31e"]
        b = ['entry 20261130T010101000001-0123abcd at 2026-11-30T01:01:01Z took 12 s', "sha 0123456789abcdef01234567"]
        self.assertEqual(self.t.masked(a), self.t.masked(b))
        self.assertNotEqual(self.t.masked(["4 assets"]), self.t.masked(["5 assets"]))

    def test_commands_split_and_classified(self):
        cmds = self.t.split_commands(["$ mode8 draft slime \\", "    --out s.png", "✓ Drafted", "", "$ ls"], True)
        self.assertEqual([c.flat for c in cmds], ["mode8 draft slime --out s.png", "ls"])
        self.assertEqual(cmds[0].output, ["✓ Drafted"])
        plain = self.t.split_commands(["# comment", "mode8 tile gem \\", "  --out g.png", "", "cd x"], False)
        self.assertEqual([c.flat for c in plain], ["mode8 tile gem --out g.png", "cd x"])
        kind = self.t.command_kind
        self.assertEqual(kind('mode8 gen "knight" --draft d.png --out k.png'), "comfy")
        self.assertEqual(kind("mode8 --json doctor"), "comfy")
        self.assertEqual(kind("mode8 cast c.json --out-dir c --dry-run"), "offline")
        self.assertEqual(kind("mode8 setup --comfy-dir ~/ComfyUI"), "setup")
        self.assertEqual(kind("mode8 studio . --port 9000"), "studio")
        self.assertEqual(kind("mode8 schema | python3 -c 'print(1)'"), "offline")

    def test_write_then_check_then_drift_fails(self):
        """--write records real output; --check passes; an edited output (a transcript older than the code) fails."""
        t = self.t
        with tempfile.TemporaryDirectory() as tmp:
            manual = Path(tmp) / "manual"
            (manual / "start").mkdir(parents=True)
            page = manual / "start" / "demo.md"
            page.write_text("---\ntitle: Demo\nsummary: x\norder: 1\n---\n\n# Demo\n\n"
                            "```bash\n$ mode8 --version\n```\n\n"
                            "```json file=cast.json\n{\"members\": []}\n```\n\n"
                            "```bash\n$ ls\n```\n\n"
                            "```bash exit=2\n$ mode8 draft knight --out hero.png\n```\n", encoding="utf-8")
            saved = (t.MANUAL, t.LOCK)
            t.MANUAL, t.LOCK = manual, Path(tmp) / "lock.json"
            try:
                res = t.run("write", [page], jobs=1)
                self.assertEqual(res.errors, [])
                text = page.read_text(encoding="utf-8")
                self.assertRegex(text, r"\$ mode8 --version\nmode8 \d+\.\d+\.\d+\n")
                self.assertIn("$ ls\ncast.json\n", text)
                self.assertIn("did you mean knight_right or knight_left?", text)
                self.assertEqual(t.run("check", [page], jobs=1).errors, [])
                lock = json.loads(t.LOCK.read_text())["blocks"]
                self.assertEqual(lock["start/demo.md#0"]["recorded"], "cpu")
                page.write_text(text.replace("$ ls\ncast.json\n", "$ ls\nhero.png\n"), encoding="utf-8")
                errors = t.run("check", [page], jobs=1).errors
                self.assertEqual(len(errors), 1)
                self.assertIn("the output of `ls` changed", errors[0])
            finally:
                t.MANUAL, t.LOCK = saved


class TestBuildManualChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(TOOLS))
        cls.bm = _load("m8_build_manual", TOOLS / "build_manual.py")
        from mode8.schema import build_schema

        cls.checker = cls.bm.CommandChecker(build_schema())

    def test_commands_flags_and_choices_are_checked_against_the_schema(self):
        check = self.checker.check
        self.assertEqual(check(["mode8", "draft", "knight_right", "--out", "h.png", "--json"]), [])
        self.assertTrue(any("no flag --colour" in e for e in check(["mode8", "draft", "slime", "--colour", "x"])))
        self.assertTrue(any("not a choice" in e for e in check(["mode8", "draft", "knight", "--out", "h.png"])))
        self.assertTrue(any("does not know spine" in e for e in check(["mode8", "export", "f", "--out-dir", "o",
                                                                          "--formats", "atlas,spine"])))
        self.assertTrue(any("no command" in e for e in check(["mode8", "zctrl"])))
        self.assertEqual(check(["mode8", "draft", "knight", "--colour", "x"], deliberate=True), [])
        self.assertEqual(check(["mode8", "layers", "add", "--asset", "hero"]), [])
        self.assertEqual(check(["mode8", "export", "<frames>", "--out-dir", "DIR"]), [])

    def test_transcripts_wrap_fold_and_show_their_exit_code(self):
        out = [f"line {i}" for i in range(20)]
        html = self.bm.render_code({"lang": "bash", "attrs": {"exit": "1"},
                                    "text": "\n".join(["$ mode8 list archetypes"] + out)})
        self.assertIn('class="term transcript', html)
        self.assertIn("Show 8 more lines", html)
        self.assertIn('class="exit check px"', html)
        self.assertIn('data-copy="mode8 list archetypes"', html)
        gen = self.bm.render_code({"lang": "bash", "attrs": {}, "text": '$ mode8 gen "knight" --out k.png'})
        self.assertIn("needs ComfyUI", gen)
        code = self.bm.render_code({"lang": "json", "attrs": {"file": "rigs/bob.json"}, "text": "{}"})
        self.assertIn('<span class="lang file">rigs/bob.json</span>', code)
        self.assertIn('<span class="nw">--out-dir</span>', self.bm.keep_words("  mode8 export f --out-dir godot/art"))

    def test_the_built_manual_keeps_old_urls_and_marks_pending_images(self):
        bm = self.bm
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "src", Path(tmp) / "out"
            (src / "start").mkdir(parents=True)
            (src / "sections.json").write_text(json.dumps({
                "sections": [{"dir": "start", "title": "Start"}], "home": "index.md",
                "redirects": {"getting-started/install.md": "start/install.md#check"}}))
            (src / "media_manifest.json").write_text(json.dumps({"media": [
                {"path": "images/start/a.png", "kind": "cpu", "size": [40, 20], "zoom": 2}]}))
            (src / "index.md").write_text("---\ntitle: Home\nsummary: s\norder: 0\n---\n\n# Home\n\n"
                                          "[old](getting-started/install.md) and [new](start/install.md).\n")
            (src / "start" / "install.md").write_text(
                "---\ntitle: Install\nsummary: s\norder: 1\n---\n\n# Install\n\n## Check\n\n"
                '![A sprite](../images/start/a.png "The caption")\n\nNo sketch here.\n')
            (src / "reference").mkdir()
            (src / "reference" / "glossary.md").write_text(
                "---\ntitle: Glossary\nsummary: s\norder: 9\n---\n\n# Glossary\n\n"
                '- **Draft**: a pose blockout. Avoid: "sketch".\n')
            saved = bm.SRC
            bm.SRC = src
            try:
                problems = bm.Problems()
                site = bm.Site(out, problems)
                site.load()
                site.write()
                site.check_media()
                bm.check_glossary(site)
            finally:
                bm.SRC = saved
            stub = (out / "getting-started" / "install.html").read_text()
            self.assertIn('url=../start/install.html#check', stub)
            page = (out / "start" / "install.html").read_text()
            self.assertIn('class="shot pending"', page)
            self.assertIn("width:80px", page)
            self.assertIn("<figcaption>The caption</figcaption>", page)
            self.assertIn('href="start/install.html"', (out / "index.html").read_text())
            self.assertTrue(any("moved page" in w for w in problems.warnings), problems.warnings)
            self.assertTrue(any("image pending" in w for w in problems.warnings), problems.warnings)
            self.assertTrue(any("say “Draft”, not “sketch”" in e for e in problems.errors), problems.errors)


if __name__ == "__main__":
    unittest.main()
