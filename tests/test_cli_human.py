"""The human layer of the CLI (BC14): terminal summaries, typo suggestions, grouped help, `mode8 list`, the
project-defaults resolver, CLI-shaped errors, doctor/setup that fix themselves, and the lazy MCP import.

Piped output (every other CLI test) must stay the JSON envelope; these tests force ``--human`` or run
the CLI on a real pseudo-terminal.
"""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import cli, doctor

sys.path.insert(0, str(Path(__file__).resolve().parent))
from timeouts import TimeLimitMixin  # noqa: E402
from mode8.errors import suggest
from mode8.humanize import Ctx, Style, render_error, render_report, resolve_format

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def run(*argv: str, cwd: str | os.PathLike | None = None, env: dict | None = None) -> tuple[int, str, str]:
    """`mode8 argv` in-process (stdout / stderr captured, never a terminal)."""
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    patch = mock.patch.dict(os.environ, env or {}, clear=False)
    try:
        if cwd is not None:
            os.chdir(cwd)
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main([str(a) for a in argv])
            except SystemExit as exc:
                code = int(exc.code or 0)
    finally:
        os.chdir(old)
    return code, out.getvalue(), err.getvalue()


def run_json(*argv: str, cwd=None) -> tuple[int, dict]:
    code, out, _ = run(*argv, "--json", cwd=cwd)
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return code, json.loads(lines[-1]) if lines else {}


def run_tty(argv: list[str], cwd: str | os.PathLike, env: dict | None = None, timeout: float = 120) -> tuple[int, str]:
    """Run `python -m mode8.cli argv` with stdout and stderr on a pseudo-terminal; returns (exit, text)."""
    if os.name != "posix":
        raise unittest.SkipTest("needs a POSIX pseudo-terminal")
    import pty
    import select

    master, slave = pty.openpty()
    full_env = {**os.environ, "PYTHONPATH": str(ROOT), "NO_COLOR": "1", "COLUMNS": "100", **(env or {})}
    full_env.pop("MODE8_FORMAT", None)
    proc = subprocess.Popen([PY, "-m", "mode8.cli", *argv], cwd=cwd, stdin=subprocess.DEVNULL, stdout=slave,
                            stderr=slave, env=full_env, close_fds=True)
    os.close(slave)
    chunks = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r, _, _ = select.select([master], [], [], 0.2)
        if r:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        elif proc.poll() is not None:
            break
    proc.wait(timeout=10)
    os.close(master)
    return proc.returncode, b"".join(chunks).decode("utf-8", "replace").replace("\r\n", "\n")


def _png(path: Path, size=(8, 8), color=(200, 32, 16, 255)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(1, size[0] - 1):
        for y in range(1, size[1] - 1):
            im.putpixel((x, y), color)
    im.save(path)
    return str(path)


class _Tmp(TimeLimitMixin, unittest.TestCase):
    time_limit = 180  # some tests run a mock HTTP server or a subprocess

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in ("MODE8_FORMAT", "COMFY_URL", "HF_ENDPOINT")}
        env["COMFY_URL"] = "http://127.0.0.1:9"
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()


# ------------------------------------------------------------------------------------------- format

class TestFormat(unittest.TestCase):
    def test_resolution_order(self) -> None:
        class Tty(io.StringIO):
            def isatty(self) -> bool:
                return True

        self.assertEqual(resolve_format(None, Tty(), {}), "human")
        self.assertEqual(resolve_format(None, io.StringIO(), {}), "json")
        self.assertEqual(resolve_format(None, Tty(), {"MODE8_FORMAT": "json"}), "json")
        self.assertEqual(resolve_format(None, io.StringIO(), {"MODE8_FORMAT": "human"}), "human")
        self.assertEqual(resolve_format("json", Tty(), {"MODE8_FORMAT": "human"}), "json")
        self.assertEqual(resolve_format(None, io.StringIO(), {"MODE8_FORMAT": "xml"}), "json")  # unknown: ignored

    def test_every_report_command_documents_the_format_switches(self) -> None:
        ap = cli._build_parser()
        for name, parser in _leaf_parsers(ap).items():
            if name.split()[0] in ("mcp", "studio"):
                continue
            with self.subTest(cmd=name):
                flags = {o for a in parser._actions for o in a.option_strings}
                self.assertTrue({"--json", "--human"} <= flags, name)
                self.assertNotIn("--format", flags)  # BC14 lead decision: switches, not --format (vs --formats)

    def test_switches_work_anywhere_and_are_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "k.png")
            for argv in (["--human", "draft", "knight_right", "--out", out],
                         ["draft", "--human", "knight_right", "--out", out],
                         ["draft", "knight_right", "--out", out, "--human"],
                         ["layers", "--human", "list", "--asset", "x", "--project-root", tmp]):
                with self.subTest(argv=argv):
                    code, text, err = run(*argv)
                    self.assertFalse(text.lstrip().startswith("{"), text + err)
            with mock.patch.dict(os.environ, {"MODE8_FORMAT": "human"}):
                code, text, _ = run("draft", "knight_right", "--out", out, "--json")
            self.assertEqual(code, 0)
            self.assertIs(json.loads(text)["ok"], True)  # an explicit switch beats MODE8_FORMAT
            code, text, err = run("--json", "list", "--human")
            self.assertEqual(code, 2)
            self.assertIn("not allowed with", err)
            # a `--json` after `--` is an argument, not the switch
            code, text, _ = run("lint", "--json", "--", "--json")
            self.assertEqual(json.loads(text)["error"]["type"], "NotFoundError")


def _leaf_parsers(ap) -> dict:
    import argparse

    out, stack = {}, [("", ap)]
    while stack:
        path, p = stack.pop()
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs and path:
            out[path] = p
        for a in subs:
            for name, sp in a.choices.items():
                stack.append((f"{path} {name}".strip(), sp))
    return out


# ------------------------------------------------------------------------------------- human output

class TestNewReportKeys(unittest.TestCase):
    """Every report key added in the round 1 quality push has a human rendering."""

    def render(self, cmd: str, report: dict, **args) -> str:
        return render_report(cmd, {"ok": True, **report}, Ctx(Style(), cwd="/w", args=args))

    def test_gen_grid_palette_pose_outline_and_rules(self) -> None:
        text = self.render("gen", {
            "out": "/w/s.png", "size": [64, 72], "pass": True, "preset": "kleinedit", "colors_used": 14,
            "native_size": [80, 90], "block": 6.5, "reduction": 1.25, "grid_fit": "reduced", "palette_fit": 0.071,
            "palette": "nes_crimson_hero", "pose_match": 0.83, "fidelity": 0.71, "outline": "auto",
            "outline_added": True, "candidates": [{"index": 1, "pass": True},
                                                  {"index": 2, "pass": False, "failed_rules": ["key_residue"]}]})
        for phrase in ("art 80x90 px on a 6.5 px grid, reduced 1.25x", "palette fit 0.071 (poor)",
                       "pose match 0.83", "fidelity 0.71", "outline added (darkest color)",
                       "#2 background left inside the sprite"):
            self.assertIn(phrase, text)
        failed = self.render("gen", {"out": "/w/s.png", "pass": False, "lint_errors": [
            {"rule": "orphan_ratio", "msg": "12% isolated pixels"}]})
        self.assertIn("looks noisy (isolated pixels): 12% isolated pixels", failed)

    def test_pixelize_draft_tile_autotile(self) -> None:
        text = self.render("pixelize", {"out": "/w/p.png", "size": [32, 32], "colors_used": 9, "native_size": [32, 32],
                                        "block": 5.0, "grid_fit": "native", "palette_fit": 0.0, "palette": None,
                                        "transparent": True, "bg_color": "#ff00ff"})
        self.assertIn("art 32x32 px on a 5 px grid, kept 1:1", text)
        self.assertIn("auto palette", text)
        self.assertIn("background #ff00ff keyed", text)
        text = self.render("draft", {"out": "/w/d.png", "source": "/w/c.png", "size": [64, 72], "colors_used": 16,
                                     "background": "#203040", "scale": 0.125, "shadow_px": 12})
        self.assertIn("Drafted d.png (64x72, 16 colors) from c.png", text)  # the draft is the subject (T11)
        self.assertIn("background #203040 keyed", text)
        self.assertIn("reduced 8.0x", text)
        text = self.render("tile", {"out": "/w/g.png", "kind": "grass", "size": [16, 16], "variants": 3,
                                    "seamless": "xy", "view": "top", "files": ["/w/g.png", "/w/g_v1.png"]})
        self.assertIn("3 variants", text)
        self.assertIn("tiles seamlessly in every direction (and with each other)", text)
        text = self.render("autotile", {"out_dir": "/w/t", "name": "t", "tile_count": 16, "layout": "blob16",
                                        "tile_size": [16, 16], "view": "side", "style": "organic",
                                        "interior_variants": 2, "godot": {"tres": "/w/t/t.tres", "physics": True,
                                                                          "occluders": True}})
        self.assertIn("side view (lip on top)", text)
        self.assertIn("2 interior variants", text)
        self.assertIn("(physics + occluders)", text)

    def test_export_ui_font_maps_verify_lint(self) -> None:
        text = self.render("export", {"out_dir": "/w/e", "name": "hero", "frame_count": 9, "formats": ["gif"],
                                      "gif": {"path": "/w/e/hero.gif", "animations": {"idle": {}, "walk": {}}},
                                      "godot_scene": {"tscn": "/w/e/hero.tscn", "kind": "character",
                                                      "actor_script": True},
                                      "maps": {"lit_frames": "/w/e/hero_lit_frames.tres", "relief": 2.0}})
        self.assertIn("one GIF per animation (2)", text)
        self.assertIn("(CharacterBody2D, mode8_actor.gd)", text)
        self.assertIn("lit SpriteFrames e/hero_lit_frames.tres", text)
        text = self.render("ui", {"out_dir": "/w/u", "pieces": {"panel": {}}, "godot": {
            "theme": "/w/u/ui_theme.tres", "font": {"size": 9, "tinted": True}, "scenes": {"health_bar": "x"}}})
        self.assertIn("font size 9, a white tint mask", text)
        self.assertIn("health bar scene", text)
        text = self.render("font", {"out_dir": "/w/f", "glyph_count": 95, "line_height": 11, "size": 9,
                                    "mono": True})
        self.assertIn("monospaced", text)
        self.assertIn("Godot font size 9 draws it 1:1", text)
        text = self.render("maps", {"out_dir": "/w/m", "count": 1, "bevel": 2.5, "relief": 2.0})
        self.assertIn("relief 2", text)
        text = self.render("verify", {"pass": True, "assets_checked": 3, "tint_masks": ["ui_font.png"],
                                      "animations": {"walk": {"pass": True, "max_foot_drift_allowed": 4,
                                                              "max_bbox_jitter_allowed": 8,
                                                              "limits_scaled": {"max_foot_drift": True}}},
                                      "godot_render": {"pass": False, "scene": "res://m.tscn", "diff_pixels": 12,
                                                       "image": "/w/f.png"}})
        self.assertIn("feet 4 px, size 8 px, scaled to the frame height", text)
        self.assertIn("1 font tint mask skipped by the palette check", text)
        self.assertIn("Godot render of res://m.tscn failed (12 pixels differ from the golden)", text)
        text = self.render("lint", {"file": "/w/s.png", "pass": False, "size": [64, 72],
                                    "metrics": {"colors": 12, "pose_match": 0.42, "art_type": "sprite"},
                                    "errors": [{"rule": "pose_match", "msg": "0.42 < 0.6"}]}, min_pose_match=0.6)
        self.assertIn("pose match 0.42 (min 0.6)", text)
        self.assertIn("sprite quality bar", text)
        self.assertIn("pose drifted from the draft: 0.42 < 0.6", text)


class TestHumanOutput(_Tmp):
    def test_starter_init_on_a_terminal(self) -> None:
        """T9-1: on a TTY, `init --template` prints at most 15 lines ending with 3 relative next commands."""
        code, text = run_tty(["init", "x", "--template", "platformer"], cwd=self.dir)
        self.assertEqual(code, 0, text)
        lines = text.rstrip("\n").splitlines()
        self.assertLessEqual(len(lines), 15, text)
        self.assertNotIn('{"ok"', text)
        self.assertNotIn(str(self.dir), text, "paths must be relative to the current directory")
        tail = [ln.strip() for ln in lines[-3:]]
        # relative next commands: run the starter's Godot project, open Studio, export ... (BC15)
        self.assertTrue(all(t.startswith(("mode8 ", "godot ")) for t in tail), tail)
        self.assertTrue(any(t.startswith("mode8 ") for t in tail), tail)
        self.assertIn("cd x", text)
        self.assertTrue((self.dir / "x" / "mode8.toml").is_file())

    def test_piped_init_is_one_json_object(self) -> None:
        proc = subprocess.run([PY, "-m", "mode8.cli", "init", "y", "--template", "platformer"], cwd=self.dir,
                              capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
        self.assertIs(json.loads(proc.stdout)["ok"], True)

    def test_human_summaries_for_offline_commands(self) -> None:
        d = self.dir
        cmds = [
            ("draft", "knight_right", "--out", "drafts/hero.png"),
            ("tile", "brick", "--out", "tiles/brick.png"),
            ("autotile", "brick", "--out-dir", "tiles/brick"),
            ("anim", "drafts/hero.png", "--rig", "humanoid", "--out-dir", "frames/hero"),
            ("export", "frames/hero", "--out-dir", "exports/hero", "--name", "hero"),
            ("lint", "drafts/hero.png", "--quality"),
            ("fx", "--kinds", "sparkle", "--out-dir", "fx", "--frame-count", "2"),
            ("ui", "--kinds", "panel", "--out-dir", "ui"),
            ("font", "--out-dir", "font"),
            ("pixelize", "drafts/hero.png", "--size", "16x18", "--colors", "8", "--out", "px.png"),
            ("maps", "frames/hero", "--out-dir", "maps"),
            ("recolor", "frames/hero", "--out-dir", "bone", "--target-palette", "nes_bone_knight"),
            ("verify", "--assets-dir", "frames"),
            ("setup", "--comfy-dir", "comfy", "--dry-run"),
            ("doctor",),
            ("list",), ("list", "palettes"), ("list", "rigs"), ("schema",),
            ("init", "--list-templates"),
            # round 1 surfaces
            ("draft", "--source", "drafts/hero.png", "--size", "32x36", "--out", "drafts/hero_small.png"),
            ("tile", "grass", "--variants", "2", "--out", "tiles/grass.png"),
            ("autotile", "ground_top", "--out-dir", "tiles/ground"),
            ("lint", "drafts/hero.png", "--art-type", "sprite", "--draft", "drafts/hero.png"),
            ("font", "--out-dir", "font_mono", "--mono"),
            ("list", "materials"),
        ]
        for argv in cmds:
            with self.subTest(argv=argv):
                code, out, err = run(*argv, "--human", cwd=d)
                self.assertIn(code, (0, 1), out + err)
                self.assertTrue(out.strip(), argv)
                self.assertFalse(out.lstrip().startswith("{"), out)
                self.assertNotIn("Traceback", out + err)
                self.assertLessEqual(len(out.splitlines()), 45, out)
                for line in out.splitlines():
                    self.assertNotIn(str(d), line, f"absolute path in: {line}")

    def test_renderer_failure_falls_back_to_a_generic_summary(self) -> None:
        text = render_report("draft", {"ok": True, "out": 5, "size": "weird"}, Ctx(Style()))
        self.assertTrue(text)
        text = render_report("no-such-command", {"ok": True, "out": "a.png", "next": ["mode8 studio /abs/x"]},
                             Ctx(Style(), cwd="/abs"))
        self.assertIn("mode8 studio x", text)

    def test_bare_mode8_and_help_pseudo_command(self) -> None:
        code, out, err = run("--human")
        self.assertEqual(code, 0)
        self.assertIn("Create", out)
        code, out, _ = run()  # JSON: still the UsageError envelope (machines made a mistake)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["error"]["type"], "UsageError")
        code, out, _ = run("help", "draft")
        self.assertEqual(code, 0)
        self.assertIn("usage: mode8 draft", out)

    def test_ctrl_c_is_exit_130_without_a_traceback(self) -> None:
        with mock.patch.object(cli, "_dispatch", side_effect=KeyboardInterrupt):
            code, out, err = run("draft", "knight_right", "--out", str(self.dir / "k.png"))
        self.assertEqual(code, 130)
        self.assertEqual(json.loads(out)["error"]["type"], "KeyboardInterrupt")
        self.assertNotIn("Traceback", err)


# ---------------------------------------------------------------------------------------- typos

class TestSuggestions(_Tmp):
    def test_suggest(self) -> None:
        from mode8.drafts import ARCHETYPES

        self.assertEqual(suggest("knigth_right", ARCHETYPES), ["knight_right"])
        self.assertEqual(suggest("knight", ARCHETYPES), ["knight_right", "knight_left"])
        self.assertEqual(suggest("--sise", ["--size", "--sheet", "--out"]), ["--size"])
        self.assertEqual(suggest("frobnicate", ["init", "draft"]), [])
        self.assertEqual(suggest("", ["a"]), [])

    def test_archetype_typo_on_a_terminal(self) -> None:
        """T9-2: `mode8 draft knigth_right --out k.png` -- at most 3 stderr lines, naming knight_right."""
        code, text = run_tty(["draft", "knigth_right", "--out", "k.png"], cwd=self.dir)
        self.assertEqual(code, 2)
        lines = text.strip().splitlines()
        self.assertLessEqual(len(lines), 3, text)
        self.assertIn("knight_right", text)
        self.assertNotIn("humanoid_left", text, "the full choice list must not be printed")

    def test_json_usage_error_carries_suggestions(self) -> None:
        code, out, err = run("draft", "knigth_right", "--out", "k.png")
        doc = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual(doc["error"]["suggestions"], ["knight_right"])
        self.assertIn("did you mean knight_right", err)

    def test_retired_format_flag_points_at_the_switches(self) -> None:
        code, out, err = run("export", "x", "--out-dir", "y", "--format", "gif")
        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertEqual(doc["error"]["suggestions"], ["--json", "--human"])
        self.assertIn("--formats", doc["error"]["hint"])  # export's file formats keep their own flag
        code, out, err = run("lint", "x.png", "--min-iou", "0.5")
        self.assertEqual(json.loads(out)["error"]["suggestions"], ["--min-pose-match"])


# --------------------------------------------------------------------------------------- help

class TestHelp(unittest.TestCase):
    def test_top_level_help_is_grouped_and_short(self) -> None:
        code, out, _ = run("--help")
        self.assertEqual(code, 0)
        self.assertLessEqual(len(out.splitlines()), 45, out)
        for group, _ in cli.COMMAND_GROUPS:
            self.assertIn(group, out)
        ap = cli._build_parser()
        commands = set(ap._subparsers._group_actions[0].choices)
        grouped = [c for _, cmds in cli.COMMAND_GROUPS for c in cmds]
        self.assertEqual(sorted(grouped), sorted(commands), "every command in exactly one help group")
        for c in commands:
            self.assertRegex(out, rf"\b{re.escape(c)}\b")

    def test_no_option_without_help_and_an_example_per_command(self) -> None:
        import argparse

        for name, parser in _leaf_parsers(cli._build_parser()).items():
            with self.subTest(cmd=name):
                self.assertTrue(cli.COMMAND_EXAMPLES.get(name), f"`mode8 {name}` needs an example")
                for action in parser._actions:
                    if isinstance(action, argparse._HelpAction):
                        continue
                    self.assertTrue(action.help and action.help != argparse.SUPPRESS,
                                    f"`mode8 {name}` {action.option_strings or action.dest} has no help")
                self.assertIn("Example", parser.format_help())

    def test_examples_parse(self) -> None:
        ap = cli._build_parser()
        for path, examples in cli.COMMAND_EXAMPLES.items():
            for ex in examples:
                with self.subTest(example=ex):
                    argv = shlex.split(ex.split("  (")[0].split(" > ")[0])[1:]
                    ns, extras = ap.parse_known_args(argv)
                    self.assertEqual(extras, [], ex)


# --------------------------------------------------------------------------------------- list

class TestList(_Tmp):
    def test_topics(self) -> None:
        for topic, key in (("palettes", "palettes"), ("archetypes", "archetypes"), ("tiles", "tile_kinds"),
                           ("rigs", "rigs"), ("templates", "templates"), ("art-types", "art_types"),
                           ("fx", "fx_kinds")):
            with self.subTest(topic=topic):
                code, doc = run_json("list", topic)
                self.assertEqual(code, 0)
                self.assertTrue(doc[key], doc)
        code, doc = run_json("list")
        self.assertEqual(set(doc["topics"]), set(cli.LIST_TOPICS))
        code, out, err = run("list", "palete")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["error"]["suggestions"], ["palettes"])

    def test_project_palettes_are_listed_first(self) -> None:
        run("init", "p", "--template", "platformer", cwd=self.dir)
        code, doc = run_json("list", "palettes", cwd=self.dir / "p")
        self.assertEqual(doc["palettes"][0]["source"], "project")


# ----------------------------------------------------------------------------- project resolver

class TestProjectDefaults(_Tmp):
    """T9-5 / BC14: inside a project, --palette, gen sizes and --project-root default to the project."""

    def setUp(self) -> None:
        super().setUp()
        code, _, err = run("init", "game", "--template", "platformer", cwd=self.dir)
        self.assertEqual(code, 0, err)
        self.root = self.dir / "game"
        self.pal = json.loads((self.root / "mode8.toml").read_text().split("default_palette = ")[1].split("\n")[0])

    def test_quickstart_works_without_palette_inside_the_project(self) -> None:
        r = self.root
        steps = [
            ("lint", "assets/hero/master.png", "--quality"),
            ("export", "assets/hero/frames", "--out-dir", "exports/hero", "--name", "hero", "--formats",
             "atlas,godot,gif,godot_scene,pixi,phaser", "--animations", "assets/hero/master.m8.json",
             "--master", "assets/hero/master.png"),
            ("recolor", "assets/hero/frames", "--out-dir", "exports/hero_bone", "--target-palette",
             "nes_bone_knight"),
            ("verify", "--assets-dir", "assets/hero"),
            ("draft", "slime", "--out", "drafts/blob.png"),
            ("tile", "sword", "--out", "drafts/sword.png"),
            ("fx", "--kinds", "explosion", "--size", "32x32", "--out-dir", "exports/fx", "--sheet",
             "exports/fx/explosion_sheet.png"),
        ]
        for argv in steps:
            with self.subTest(argv=argv):
                code, doc = run_json(*argv, cwd=r)
                self.assertEqual(code, 0, doc)
        code, doc = run_json("lint", "assets/hero/master.png", cwd=r)
        self.assertEqual(doc["project_defaults"]["palette"], self.pal)
        code, doc = run_json("lint", "hero/master.png", cwd=r / "assets")  # any depth below the root
        self.assertEqual(doc["project_defaults"]["palette"], self.pal)
        code, doc = run_json("lint", str(r / "assets/hero/master.png"), cwd=self.dir)  # outside: no default
        self.assertNotIn("project_defaults", doc)

    def test_project_palette_names_resolve(self) -> None:
        (self.root / "palettes" / "mine.gpl").write_text("GIMP Palette\nName: mine\n#\n255 0 0 red\n0 0 0 k\n")
        code, doc = run_json("draft", "slime", "--palette", "mine", "--out", "d.png", cwd=self.root)
        self.assertEqual(code, 0, doc)
        code, doc = run_json("draft", "slime", "--palette", "mine", "--out", "d.png", cwd=self.dir)
        self.assertEqual(code, 2)
        self.assertEqual(doc["error"]["param"], "palette")

    def test_gen_takes_palette_and_size_from_the_project(self) -> None:
        seen = {}

        def fake(**kw):
            seen.update(kw)
            return {"pass": True, "out": kw["out_path"], "size": list(kw["size"])}

        with mock.patch.object(cli, "generate_asset", side_effect=fake):
            # a sprite drawn from the prompt alone (style preset: kleinedit would need a --draft)
            code, doc = run_json("gen", "a knight", "--preset", "style", "--out", "k.png", cwd=self.root)
        self.assertEqual(code, 0, doc)
        self.assertTrue(seen["palette_path"].endswith(f"{self.pal}.gpl"))
        cfg_size = [int(v) for v in (self.root / "mode8.toml").read_text().split("default_size = [")[1]
                    .split("]")[0].split(",")]
        self.assertEqual(list(seen["size"]), cfg_size)
        self.assertEqual(doc["project_defaults"]["size"], cfg_size)
        with mock.patch.object(cli, "generate_asset", side_effect=fake):
            run_json("gen", "a potion", "--art-type", "icon", "--out", "p.png", cwd=self.root)
        self.assertIsNone(seen["size"])  # a non-sprite art type keeps its own size

    def test_layers_and_import_find_the_project(self) -> None:
        code, doc = run_json("layers", "list", "--asset", "hero", cwd=self.root / "assets")
        self.assertEqual(code, 0, doc)
        self.assertEqual(doc["asset"], "hero")
        _png(self.dir / "s.png", (8, 8))
        code, doc = run_json("import", str(self.dir / "s.png"), "--name", "blob", cwd=self.root / "assets" / "hero")
        self.assertEqual(code, 0, doc)
        self.assertEqual(Path(doc["project_root"]).resolve(), self.root.resolve())
        self.assertFalse((self.root / "assets" / "hero" / "mode8.toml").exists(), "no nested project")

    def test_broken_default_palette_is_explained(self) -> None:
        cfg = self.root / "mode8.toml"
        cfg.write_text(cfg.read_text().replace(f'"{self.pal}"', '"nope_palette"'))
        code, doc = run_json("draft", "slime", "--out", "d.png", cwd=self.root)
        self.assertEqual(code, 2)
        self.assertIn("default_palette", doc["error"]["msg"])
        self.assertIn("mode8.toml", doc["error"]["hint"])


# ----------------------------------------------------------------------------------- 30 mistakes

class TestMistakes(_Tmp):
    """T9-5: a table of common mistakes. Each is exit 2 with a typed error that names its parameter (InputError),
    says the flag (not the Python parameter), suggests a fix where one is close, and gives a next step; on a
    terminal it is at most 3 stderr lines and nothing on stdout."""

    def setUp(self) -> None:
        super().setUp()
        d = self.dir
        self.sprite = _png(d / "sprites" / "hero.png")
        (d / "frames").mkdir()
        _png(d / "frames" / "hero_idle_0.png")
        (d / "afile").write_text("x")
        (d / "adir").mkdir()
        run("init", "proj", cwd=d)

    def table(self):
        s = "sprites/hero.png"
        return [
            # argv, error type, param, a suggestion that must be offered
            (["draft", "knigth_right", "--out", "k.png"], "UsageError", None, "knight_right"),
            (["inti"], "UsageError", None, "init"),
            (["exprot", "x"], "UsageError", None, "export"),
            (["lint", s, "--sise", "3"], "UsageError", None, "--size"),
            (["tile", "brik", "--out", "t.png"], "UsageError", None, "brick"),
            (["anim", s, "--rig", "humanoyd", "--out-dir", "f"], "UsageError", None, "humanoid"),
            (["doctor", "--preset", "klein"], "UsageError", None, "kleinedit"),
            (["schema", "--section", "limts"], "UsageError", None, "limits"),
            (["list", "archetype"], "UsageError", None, "archetypes"),
            (["draft", "knight_right", "--size", "0x4", "--out", "k.png"], "UsageError", None, None),
            (["fx", "--kinds", "explosion", "--out-dir", "f", "--frame-count", "0"], "UsageError", None, None),
            (["draft"], "UsageError", None, None),
            (["draft", "knight_right", "--palette", "gamebouy", "--out", "k.png"], "InputError", "palette",
             "gameboy_dmg"),
            (["pixelize", s, "--out", "p.png", "--palette", "vibrant16"], "InputError", "palette", "vibrant_16"),
            (["lint", "sprits/hero.png"], "NotFoundError", None, "sprites/hero.png"),
            (["lint", "sprites/hreo.png"], "NotFoundError", None, "sprites/hero.png"),
            (["export", "framez", "--out-dir", "e"], "NotFoundError", None, None),
            (["export", s, "--out-dir", "e", "--formats", "atlas,gfi"], "InputError", "formats", "gif"),
            (["export", s, "--out-dir", "e", "--gif-scale", "0"], "InputError", "gif_scale", None),
            (["export", s, "--out-dir", "afile"], "InputError", "out_dir", None),
            (["init", "x", "--template", "platfromer"], "InputError", "template", "platformer"),
            (["init", "x", "--force"], "InputError", "force", None),
            (["init", "x", "--template", "platformer", "--default-palette", "vibrant_16"], "InputError",
             "default_palette", None),
            # BC4: no palette is an auto palette now; kleinedit (the default preset) still needs a draft
            (["gen", "a knight", "--out", "g.png"], "InputError", "draft", None),
            (["anim", s, "--out-dir", "f"], "InputError", "rig", None),
            (["draft", "knight_right", "--out", "k.txt"], "InputError", None, None),
            (["draft", "knight_right", "--out", "adir"], "InputError", None, None),
            (["draft", "knight_right", "--out", "afile/k.png"], "InputError", "out", None),
            (["lint", s, "--quality-rules", "jagies"], "InputError", "quality_rules", "jaggies"),
            (["layers", "list", "--asset", "hero"], "InputError", "project_root", None),
            (["layers", "list", "--project-root", "proj", "--asset", "nobody"], "NotFoundError", None, None),
            (["recolor", s, "--out-dir", "r"], "InputError", "target_palette", None),
            (["recolor", s, "--out-dir", "r", "--shader", "--variants", "oops"], "InputError", "variants", None),
            (["verify"], "InputError", "assets_dir", None),
            (["ui", "--out-dir", "u", "--source", s, "--size", "8x8"], "InputError", "size", None),
        ]

    def test_table(self) -> None:
        rows = self.table()
        self.assertGreaterEqual(len(rows), 30)
        snake = re.compile(r"(?<![-\w])[a-z]+_[a-z0-9_]+(?![\w-])")
        for argv, etype, param, sugg in rows:
            with self.subTest(argv=argv):
                code, out, err = run(*argv, cwd=self.dir)
                self.assertEqual(code, 2, out + err)
                e = json.loads(out.strip().splitlines()[-1])["error"]
                self.assertEqual(e["type"], etype, e)
                if param:
                    self.assertEqual(e.get("param"), param, e)
                if sugg:
                    self.assertIn(sugg, e.get("suggestions") or [], e)
                if etype != "UsageError":
                    self.assertTrue(e.get("hint"), f"no next step: {e}")
                    parser = cli._subparser(cli._build_parser(), " ".join(a for a in argv[:2] if not a.startswith(
                        "-")) if argv[0] in ("layers", "aseprite") else argv[0])
                    dests = {a.dest for a in parser._actions if a.option_strings}
                    leaked = [w for w in snake.findall(e["msg"]) if w in dests]
                    self.assertEqual(leaked, [], f"Python parameter names instead of flags: {e['msg']}")
                code, hout, herr = run(*argv, "--human", cwd=self.dir)
                self.assertEqual(code, 2)
                self.assertEqual(hout, "", "a human-format error prints nothing on stdout")
                self.assertLessEqual(len(herr.strip().splitlines()), 3, herr)
                self.assertTrue(herr.startswith("error:"), herr)
                if sugg:
                    self.assertIn(sugg, herr)

    def test_unexpected_errors_get_a_hint_too(self) -> None:
        with mock.patch.object(cli, "make_draft", side_effect=RuntimeError("boom")):
            code, doc = run_json("draft", "knight_right", "--out", str(self.dir / "k.png"))
        self.assertEqual(code, 3)
        self.assertIn("issues", doc["error"]["hint"])


# ------------------------------------------------------------------------------------ doctor / setup

PAYLOAD = bytes(range(256)) * 4096  # 1 MiB


class _FakeAI:
    """A ComfyUI that lists the model files of a real folder, and a Range-capable model host."""

    def __init__(self, comfy_dir: Path, fail_after: int | None = None) -> None:
        self.comfy_dir = comfy_dir
        self.fail_after = fail_after
        self.ranges: list[str | None] = []
        outer = self

        class Comfy(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/system_stats":
                    body = {"system": {"comfyui_version": "test"}, "devices": [{"name": "cuda:0 Test GPU : native"}]}
                elif self.path == "/object_info":
                    body = outer.object_info()
                elif self.path == "/internal/folder_paths":
                    body = {"checkpoints": [str(outer.comfy_dir / "models" / "checkpoints")]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Host(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                rng = self.headers.get("Range")
                outer.ranges.append(rng)
                start = int(rng[6:].split("-")[0]) if rng else 0
                body = PAYLOAD[start:]
                self.send_response(206 if rng else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if outer.fail_after is not None and not rng:
                    self.wfile.write(body[:outer.fail_after])
                    self.wfile.flush()
                    self.connection.shutdown(2)  # drop mid-file
                    return
                self.wfile.write(body)

        self.servers = []
        for handler in (Comfy, Host):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.servers.append(srv)
        self.comfy_url = f"http://127.0.0.1:{self.servers[0].server_address[1]}"
        self.host_url = f"http://127.0.0.1:{self.servers[1].server_address[1]}"

    def object_info(self) -> dict:
        nodes = sorted({n for ns in doctor.REQUIRED_NODES.values() for n in ns})
        info = {n: {"input": {"required": {}}} for n in nodes}
        for m in doctor.MODEL_MANIFEST:
            cls, field = m["loader"]
            folder = self.comfy_dir / "models" / m["subfolder"]
            files = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
            slot = info[cls]["input"]["required"].setdefault(field, [[], {}])
            slot[0] = sorted(set(slot[0]) | set(files))
        return info

    def close(self) -> None:
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()


class TestDoctorSetup(_Tmp):
    def setUp(self) -> None:
        super().setUp()
        for k in [k for k in os.environ if k.startswith("MODE8_")]:
            del os.environ[k]
        self.comfy = self.dir / "ComfyUI"
        (self.comfy / "models" / "checkpoints").mkdir(parents=True)
        for m in doctor.MODEL_MANIFEST:
            if m["key"] == "zimage_pixel_lora":
                continue
            f = self.comfy / "models" / m["subfolder"] / m["filename"]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"w")
        self.fake = _FakeAI(self.comfy)
        os.environ["HF_ENDPOINT"] = self.fake.host_url

    def tearDown(self) -> None:
        self.fake.close()
        super().tearDown()

    def test_hint_fixes_the_one_missing_model(self) -> None:
        """T9-3: the hinted command downloads exactly what is missing and doctor then exits 0."""
        code, doc = run_json("doctor", "--comfy-url", self.fake.comfy_url)
        self.assertEqual(code, 1)
        self.assertEqual([m["filename"] for m in doc["missing_models"]], ["pixel_art_style_z_image_turbo.safetensors"])
        self.assertEqual(doc["comfy_dir"], str(self.comfy))
        self.assertEqual(len(doc["setup_commands"]), 1)
        argv = shlex.split(doc["setup_commands"][0])
        self.assertEqual(argv[:2], ["mode8", "setup"])
        self.assertIn("--preset", argv)
        self.assertEqual(doc["environment"]["mode8_version"], cli.__version__)
        self.assertIn("mcp", doc["environment"]["extras"])
        code, rep = run_json(*argv[1:])
        self.assertEqual(code, 0, rep)
        self.assertEqual([f["status"] for f in rep["files"] if f["status"] != "exists"], ["downloaded"])
        code, doc = run_json("doctor", "--comfy-url", self.fake.comfy_url)
        self.assertEqual(code, 0, doc)
        self.assertIs(doc["pass"], True)

    def test_interrupted_download_resumes(self) -> None:
        self.fake.close()
        self.fake = _FakeAI(self.comfy, fail_after=300_000)
        os.environ["HF_ENDPOINT"] = self.fake.host_url
        code, rep = run_json("setup", "--comfy-dir", str(self.comfy), "--preset", "style")
        self.assertEqual(code, 1, rep)
        failed = [f for f in rep["files"] if f["status"] == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertGreater(failed[0]["partial_bytes"], 0)
        dry = run_json("setup", "--comfy-dir", str(self.comfy), "--preset", "style", "--dry-run")[1]
        self.assertEqual([f["partial_bytes"] for f in dry["files"] if f.get("partial_bytes")], [300_000])
        self.fake.fail_after = None
        code, rep = run_json("setup", "--comfy-dir", str(self.comfy), "--preset", "style")
        self.assertEqual(code, 0, rep)
        self.assertEqual(self.fake.ranges[-1], "bytes=300000-")
        lora = self.comfy / "models" / "loras" / "pixel_art_style_z_image_turbo.safetensors"
        self.assertEqual(lora.read_bytes(), PAYLOAD)
        self.assertEqual(list(self.comfy.rglob("*.part")), [])

    def test_dry_run_reports_sizes(self) -> None:
        code, rep = run_json("setup", "--comfy-dir", str(self.dir / "fresh"), "--preset", "kleinedit", "--dry-run")
        self.assertEqual(code, 0)
        self.assertGreater(rep["total_bytes"], 1e9)
        self.assertTrue(all(f["size_bytes"] for f in rep["files"]))
        code, out, _ = run("setup", "--comfy-dir", str(self.dir / "fresh"), "--dry-run", "--human")
        self.assertIn("GB", out)

    def test_setup_shows_a_progress_line_on_a_terminal(self) -> None:
        code, text = run_tty(["setup", "--comfy-dir", str(self.comfy), "--preset", "style"], cwd=self.dir,
                             env={"HF_ENDPOINT": self.fake.host_url})
        self.assertEqual(code, 0, text)
        self.assertIn("pixel_art_style_z_image_turbo.safetensors", text)
        self.assertRegex(text, r"\r.*setup.*(MB|KB)")  # the self-updating line
        self.assertIn("mode8 doctor", text)


# -------------------------------------------------------------------------------------- lazy MCP

class TestLazyMcp(unittest.TestCase):
    def test_cli_import_does_not_load_the_mcp_sdk(self) -> None:
        code = ("import sys, mode8.cli, mode8.mcp_server; "
                "print(sorted(m for m in sys.modules if m.split('.')[0] == 'mcp'))")
        proc = subprocess.run([PY, "-c", code], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "[]")

    def test_version_is_fast(self) -> None:
        best = min(_timed([PY, "-m", "mode8.cli", "--version"]) for _ in range(3))
        self.assertLess(best, 1.0, "mode8 --version should not import the heavy optional extras (~0.2 s idle)")


def _timed(argv) -> float:
    t0 = time.monotonic()
    subprocess.run(argv, capture_output=True, cwd=ROOT, check=True)
    return time.monotonic() - t0


class TestRenderError(unittest.TestCase):
    def test_three_lines_max(self) -> None:
        text = render_error({"type": "InputError", "msg": "x " * 500, "suggestions": ["a", "b", "c", "d"],
                             "hint": "do this"}, Ctx(Style()), usage="usage: mode8 x", example="mode8 x y")
        self.assertLessEqual(len(text.splitlines()), 3)
        self.assertIn("did you mean a or b or c?", text)


if __name__ == "__main__":
    unittest.main()
