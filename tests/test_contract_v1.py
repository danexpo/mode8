"""The v1 contract rules, enforced mechanically across CLI, MCP and Studio.

(a) Naming: every CLI long flag of a command with an MCP counterpart is the kebab-case of an MCP
    parameter of that tool (a toggle's negation is ``--no-<param>``); the few exceptions are listed in
    :data:`CLI_ONLY_FLAGS` / :data:`MCP_DEFERRED_FLAGS`, each with its reason.
(b) Envelope: every CLI subcommand that succeeds prints one JSON object whose ``ok`` is ``true``.
(c) Studio errors: 400 / 401 / 403 / 404 / 409 / 500 bodies are ``{ok: false, error: {type, msg}}``.
(d) Exit codes: an ``InputError`` exits 2 (``error.type == "InputError"``); runtime failures exit 3.
(e) Report shapes: no ``ui`` / ``font`` / ``export`` report key changes type between invocations.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import cli
from mode8 import mcp_server

try:
    from starlette.testclient import TestClient

    from mode8.studio import create_app
    from mode8.studio.app import Studio

    HAS_STUDIO = True
except ImportError:  # pragma: no cover - optional extra
    HAS_STUDIO = False

PALETTE = "nes_crimson_hero"

# --------------------------------------------------------------------------------------------- (a)

# CLI command (subcommand path) -> MCP tools whose parameters its flags must name.
LAYER_TOOLS = ("mode8_project_layers", "mode8_project_save_layer", "mode8_project_edit_layers")
CLI_TO_MCP: dict[str, tuple[str, ...]] = {
    "draft": ("mode8_draft",),
    "gen": ("mode8_gen",),
    "icons": ("mode8_icons",),
    "inpaint": ("mode8_inpaint",),
    "anim": ("mode8_anim",),
    "tile": ("mode8_tile",),
    "autotile": ("mode8_autotile",),
    "export": ("mode8_export",),
    "maps": ("mode8_maps",),
    "import": ("mode8_import",),
    "lint": ("mode8_lint",),
    "pixelize": ("mode8_pixelize",),
    "doctor": ("mode8_doctor",),
    "verify": ("mode8_verify",),
    "recolor": ("mode8_recolor",),
    "fx": ("mode8_fx",),
    "ui": ("mode8_ui",),
    "font": ("mode8_font",),
    "compose vn": ("mode8_compose_vn",),
    "compose iso": ("mode8_compose_iso",),
    "init": ("mode8_project_init",),
    **{f"layers {action}": LAYER_TOOLS for action in ("list", "add", "set", "delete", "reorder", "merge-down", "flatten")},
}

# Commands with no MCP tool at all (nothing to compare against), with the reason.
CLI_WITHOUT_MCP = {
    "cast": "batch manifest runner over gen (no MCP tool in v1)",
    "parts": "part map authoring (no MCP tool in v1)",
    "aseprite export": "Aseprite file IO (no MCP tool in v1)",
    "aseprite import": "Aseprite file IO (no MCP tool in v1)",
    "setup": "downloads model files into a ComfyUI install (operator task, not an agent tool)",
    "skill": "installs the bundled agent SKILL.md and prints MCP client setup (operator onboarding task)",
    "mcp": "starts the MCP server itself",
    "studio": "starts the Studio server",
    "schema": "prints this contract",
    "list": "prints the names a flag accepts; MCP tools carry their choices in the input-schema enums and the "
            "mode8://palettes / mode8://archetypes resources",
}

# Global CLI switches accepted by every command (anywhere on the line): the CLI's report format. MCP
# results are always JSON, so there is nothing to align them with.
GLOBAL_FLAGS = {"--json": "print the JSON envelope (the default when piped)",
                "--human": "print the human summary (the default on a terminal)",
                "--quiet": "print nothing on success (T9-8); MCP results are always returned"}
# The dest each global switch stores into.
GLOBAL_FLAG_DESTS = {"--json": "format", "--human": "format", "--quiet": "quiet"}

# Flags that are genuinely CLI concepts: there is no MCP parameter to align them with.
CLI_ONLY_FLAGS = {
    ("lint", "--quality-strict"): "turns quality warnings into exit code 1; MCP results have no exit code "
                                  "(the report's quality.pass carries the same information)",
    ("init", "--list-templates"): "a listing mode of the CLI command; MCP tools list their choices in the "
                                  "input schema (mode8_project_init.template enum)",
    ("init", "--default-palette"): "plain `mode8 init` (no template) has no MCP tool: mode8_project_init only "
                                   "scaffolds templates, whose palette is fixed",
    ("init", "--default-size"): "as --default-palette: template sizes are fixed",
    ("init", "--comfy-url"): "as --default-palette: written to a NEW mode8.toml by plain `mode8 init` only",
    **{(f"layers {a}", "--actor"): "the CLI journals as any actor; MCP edits are always journaled as 'agent'"
       for a in ("list", "add", "set", "delete", "reorder", "merge-down", "flatten")},
}

# Flags whose MCP parameter is deliberately deferred: adding them is a post-1.0 additive change
# (spec D: "Adding missing MCP params like godot_res_prefix/padding"). The names are already canonical.
MCP_DEFERRED_FLAGS = {
    ("inpaint", "--sheet-cols"),  # the CLI wraps the review-sheet renderer per process; MCP's threads cannot
    ("gen", "--key-tol"), ("gen", "--no-despill"),
    ("gen", "--midnight-sky"), ("gen", "--sheet-cols"), ("gen", "--workflow"),
    ("anim", "--parts"),
    ("export", "--padding"),
    ("lint", "--metric"), ("lint", "--no-allow-outline-black"),
    ("pixelize", "--preview"),
    ("verify", "--check-interior-black"), ("verify", "--exclude"), ("verify", "--godot-bin"),
    ("verify", "--quality-strict"),
}

# Named antonyms of a boolean parameter (instead of `--no-<param>`).
ANTONYMS = {"--hidden": "visible"}

# Positionals that are not an MCP parameter of the same name, with the reason.
POSITIONAL_EXCEPTIONS = {
    ("init", "directory"): "spec C: `init` keeps a positional DIR; its JSON report uses project_root",
}


def _snake(flag: str) -> str:
    return flag.lstrip("-").replace("-", "_")


def _commands(parser: argparse.ArgumentParser, prefix: str = "") -> dict[str, argparse.ArgumentParser]:
    out: dict[str, argparse.ArgumentParser] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                path = f"{prefix} {name}".strip()
                nested = _commands(sub, path)
                if nested:
                    out.update(nested)
                else:
                    out[path] = sub
    return out


class TestCliMcpNaming(unittest.TestCase):
    def setUp(self) -> None:
        self.commands = _commands(cli._build_parser())
        self.specs = mcp_server._tool_specs()

    def _params(self, cmd: str) -> set[str]:
        return {p for tool in CLI_TO_MCP[cmd] for p in self.specs[tool]["schema"]["properties"]}

    def test_every_command_is_classified(self) -> None:
        self.assertEqual(set(self.commands), set(CLI_TO_MCP) | set(CLI_WITHOUT_MCP))
        for cmd, tools in CLI_TO_MCP.items():
            for tool in tools:
                self.assertIn(tool, self.specs, cmd)

    def test_cli_flags_are_the_kebab_case_of_mcp_params(self) -> None:
        for cmd in CLI_TO_MCP:
            params = self._params(cmd)
            for action in self.commands[cmd]._actions:
                if isinstance(action, argparse._HelpAction):
                    continue
                longs = [f for f in action.option_strings if f.startswith("--")]
                with self.subTest(cmd=cmd, arg=longs or action.dest):
                    if not action.option_strings:
                        if (cmd, action.dest) in POSITIONAL_EXCEPTIONS:
                            continue
                        self.assertIn(action.dest, params, f"positional {action.dest} of `mode8 {cmd}`")
                        continue
                    self.assertEqual(len(longs), 1, f"`mode8 {cmd}` {longs}: one long flag per argument (no aliases)")
                    flag = longs[0]
                    if flag in GLOBAL_FLAGS:
                        self.assertEqual(action.dest, GLOBAL_FLAG_DESTS[flag], f"{flag} is a global output switch")
                        continue
                    if (cmd, flag) in CLI_ONLY_FLAGS or (cmd, flag) in MCP_DEFERRED_FLAGS:
                        self.assertNotIn(_snake(flag).removeprefix("no_"), params - {"visible"},
                                         f"{flag} is listed as an exception but MCP has the parameter")
                        continue
                    name = _snake(flag)
                    if name in params:
                        self.assertEqual(action.dest, name, f"{flag} must store into dest {name!r}")
                        continue
                    # A toggle's negation: --no-<param> (or a named antonym) storing into <param>.
                    expected = ANTONYMS.get(flag) or (name[3:] if name.startswith("no_") else None)
                    self.assertIsNotNone(expected, f"`mode8 {cmd} {flag}` has no MCP parameter {name!r} in "
                                         f"{CLI_TO_MCP[cmd]}")
                    self.assertEqual(action.dest, expected, f"{flag} must store into {expected!r}")
                    self.assertIn(expected, params, f"{flag} negates {expected!r}, which MCP must have")

    def test_exception_tables_name_real_flags(self) -> None:
        for cmd, flag in list(CLI_ONLY_FLAGS) + sorted(MCP_DEFERRED_FLAGS):
            with self.subTest(cmd=cmd, flag=flag):
                flags = {f for a in self.commands[cmd]._actions for f in a.option_strings}
                self.assertIn(flag, flags)
                self.assertNotIn((cmd, flag), CLI_ONLY_FLAGS if (cmd, flag) in MCP_DEFERRED_FLAGS else ())

    def test_renamed_flags_are_gone(self) -> None:
        # --format is gone everywhere (BC14: --json / --human); lint --min-iou became --min-pose-match and
        # gen --strength left with the zctrl preset (BC6, BC8); draft takes --source like ui / tile / fx.
        removed = {"export": ["--format"], "ui": ["--format", "--from"], "font": ["--format"],
                   "autotile": ["--format"], "recolor": ["--from", "--to", "--map"], "import": ["--project"],
                   "aseprite export": ["--project", "--layers", "--depth"],
                   "verify": ["--project-dir", "--anim-include-root"],
                   "gen": ["--key", "--outline", "--no-outline", "--strength", "--format"],
                   "lint": ["--min-iou", "--format"], "draft": ["--from", "--format"],
                   "init": ["--palette", "--size"],
                   "layers add": ["--project", "--image", "--id", "--above", "--below"],
                   "layers set": ["--project", "--image", "--layer"], "layers delete": ["--layer"],
                   "layers merge-down": ["--layer"], "tile": ["--src"], "fx": ["--src", "--frames"]}
        for cmd, flags in removed.items():
            have = {f for a in self.commands[cmd]._actions for f in a.option_strings}
            for flag in flags:
                with self.subTest(cmd=cmd, flag=flag):
                    self.assertNotIn(flag, have)
        for gone in ("layers remove", "layers order", "layers merge"):
            self.assertNotIn(gone, self.commands)
        positionals = {cmd: {a.dest for a in p._actions if not a.option_strings} for cmd, p in self.commands.items()}
        for cmd in ("pixelize", "import", "aseprite import"):
            self.assertIn("source", positionals[cmd])
            self.assertNotIn("src", positionals[cmd])
        for tool, spec in self.specs.items():  # no MCP parameter is called `src` / `layer` / `min_iou` any more
            with self.subTest(tool=tool):
                self.assertFalse({"src", "layer", "min_iou", "from_image"} & set(spec["schema"]["properties"]))
        for cmd, parser in self.commands.items():  # the report-format switches replaced --format everywhere
            with self.subTest(cmd=cmd):
                flags = {f for a in parser._actions for f in a.option_strings}
                self.assertNotIn("--format", flags)
                if cmd not in ("mcp", "studio"):
                    self.assertTrue({"--json", "--human"} <= flags, cmd)


# --------------------------------------------------------------------------------------------- (b)

def run_cli(*argv: str) -> tuple[int, dict]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:  # argparse usage errors
            code = int(exc.code or 0)
    text = out.getvalue().strip()
    return code, (json.loads(text.splitlines()[-1]) if text else {})


def _png(path: Path, size=(8, 8), color=(200, 40, 40, 255)) -> str:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(1, size[0] - 1):
        for y in range(1, size[1] - 1):
            im.putpixel((x, y), color)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return str(path)


# Subcommands this test does not run, with the reason (everything else must be covered below).
NOT_RUN = {
    "gen": "needs a running ComfyUI",
    "icons": "needs a running ComfyUI (its pass / exit 1 is checked with a mocked generator)",
    "inpaint": "needs a running ComfyUI",
    "mcp": "long-running stdio server (prints no JSON document)",
    "studio": "long-running HTTP server (prints no JSON document)",
}


class TestCliSuccessEnvelope(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in ("COMFY_URL",)}
        env["COMFY_URL"] = "http://127.0.0.1:9"  # doctor: unreachable, fast
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def _ok(self, *argv: str, codes=(0,)) -> dict:
        code, doc = run_cli(*argv)
        self.assertIn(code, codes, f"mode8 {' '.join(argv)} -> {code}: {doc}")
        self.assertIs(doc.get("ok"), True, f"mode8 {' '.join(argv)}: {doc}")
        return doc

    def test_every_subcommand_success_prints_ok_true(self) -> None:
        d = self.dir
        covered: set[str] = set()

        def ok(cmd: str, *argv: str, codes=(0,)) -> dict:
            covered.add(cmd)
            return self._ok(*argv, codes=codes)

        ok("schema", "schema", "--section", "exit_codes")
        ok("list", "list", "palettes")
        ok("init", "init", str(d / "proj"))
        ok("init", "init", "--list-templates")
        root = str(d / "proj")
        ok("draft", "draft", "knight_right", "--out", str(d / "draft.png"), "--palette", PALETTE)
        ok("tile", "tile", "brick", "--out", str(d / "brick.png"), "--palette", PALETTE)
        sprite = str(d / "brick.png")
        ok("lint", "lint", sprite, "--palette", PALETTE, codes=(0, 1))
        ok("pixelize", "pixelize", sprite, "--out", str(d / "px.png"), "--size", "8x8", "--colors", "4")
        ok("parts", "parts", str(d / "draft.png"), "--out", str(d / "parts.png"))
        ok("anim", "anim", str(d / "draft.png"), "--rig", "humanoid", "--out-dir", str(d / "anim"), "--frames", "idle")
        ok("export", "export", str(d / "anim"), "--out-dir", str(d / "exp"), "--formats", "atlas")
        ok("maps", "maps", sprite, "--out-dir", str(d / "maps"))
        ok("recolor", "recolor", sprite, "--out-dir", str(d / "rc"), "--target-palette", "nes_bone_knight")
        ok("fx", "fx", "--kinds", "sparkle", "--out-dir", str(d / "fx"), "--palette", PALETTE, "--size", "16x16")
        ok("ui", "ui", "--kinds", "panel", "--out-dir", str(d / "ui"), "--palette", PALETTE)
        ok("font", "font", "--out-dir", str(d / "font"))
        bd = d / "bd.png"
        Image.new("RGB", (128, 96), (20, 20, 44)).save(bd)
        ok("compose vn", "compose", "vn", str(bd), "--text", "Hello.", "--palette", "pc98_16",
           "--out", str(d / "cvn.png"), codes=(0, 1))
        iso_spec = d / "iso.json"
        iso_spec.write_text(json.dumps({"size": [160, 100], "palette": "isometric_terracotta",
                                        "tiles": {"G": "kind:iso_grass"}, "grid": [["G:0", "G:1"]]}), encoding="utf-8")
        ok("compose iso", "compose", "iso", str(iso_spec), "--out", str(d / "ciso.png"), codes=(0, 1))
        ok("autotile", "autotile", "brick", "--out-dir", str(d / "at"), "--palette", PALETTE, codes=(0, 1))
        ok("aseprite export", "aseprite", "export", str(d / "anim"), "--out", str(d / "a.aseprite"))
        ok("aseprite import", "aseprite", "import", str(d / "a.aseprite"), "--out-dir", str(d / "ase"))
        ok("import", "import", str(d / "brick.png"), "--project-root", root, "--name", "brick")
        ok("layers list", "layers", "list", "--project-root", root, "--asset", "brick")
        ok("layers add", "layers", "add", "--project-root", root, "--asset", "brick", "--name", "Top",
           "--layer-id", "top", "--position", "above:base")
        ok("layers set", "layers", "set", "--project-root", root, "--asset", "brick", "--layer-id", "top",
           "--opacity", "128", "--hidden")
        ok("layers reorder", "layers", "reorder", "--project-root", root, "--asset", "brick", "--order", "top,base")
        ok("layers merge-down", "layers", "merge-down", "--project-root", root, "--asset", "brick", "--layer-id",
           "base")
        ok("layers add", "layers", "add", "--project-root", root, "--asset", "brick", "--layer-id", "extra")
        ok("layers delete", "layers", "delete", "--project-root", root, "--asset", "brick", "--layer-id", "extra")
        ok("layers flatten", "layers", "flatten", "--project-root", root, "--asset", "brick")
        ok("verify", "verify", "--assets-dir", str(d / "anim"), codes=(0, 1))
        ok("doctor", "doctor", codes=(0, 1))
        ok("setup", "setup", "--comfy-dir", str(d / "comfy"), "--dry-run")
        ok("skill", "skill")
        ok("skill", "skill", "--mcp-config", "all")
        ok("skill", "skill", "--install", "claude", "--dir", str(d / "skill-proj"))
        manifest = d / "cast.json"
        manifest.write_text(json.dumps({"palette": PALETTE, "members": [
            {"name": "a", "archetype": "knight_right", "prompt": "knight"}]}), encoding="utf-8")
        ok("cast", "cast", str(manifest), "--out-dir", str(d / "cast"), "--dry-run", codes=(0, 1))

        every = set(_commands(cli._build_parser()))
        self.assertEqual(every - covered - set(NOT_RUN), set(), "subcommands without an ok:true check")


# --------------------------------------------------------------------------------------------- (d)

class TestCliExitCodes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def assert_input_error(self, *argv: str) -> dict:
        code, doc = run_cli(*argv)
        self.assertEqual(code, 2, f"mode8 {' '.join(argv)}: {doc}")
        self.assertIs(doc["ok"], False)
        self.assertEqual(doc["error"]["type"], "InputError", doc)
        self.assertIsInstance(doc["error"]["msg"], str)
        return doc["error"]

    def assert_runtime_error(self, *argv: str, type: str | None = None) -> dict:
        code, doc = run_cli(*argv)
        self.assertEqual(code, 3, f"mode8 {' '.join(argv)}: {doc}")
        self.assertIs(doc["ok"], False)
        self.assertNotIn(doc["error"]["type"], ("InputError", "UsageError"))
        if type is not None:
            self.assertEqual(doc["error"]["type"], type)
        return doc["error"]

    def test_input_errors_exit_2(self) -> None:
        d = str(self.dir)
        sprite = _png(self.dir / "s.png")
        self.assert_input_error("export", sprite, "--out-dir", d + "/e", "--formats", "bogus")
        self.assert_input_error("ui", "--out-dir", d + "/u", "--formats", "png,nope")
        self.assert_input_error("ui", "--out-dir", d + "/u", "--kinds", "nope")
        self.assert_input_error("ui", "--out-dir", d + "/u", "--source", sprite, "--size", "8x8")
        self.assert_input_error("font", "--out-dir", d + "/f", "--scale", "99")
        self.assert_input_error("font", "--out-dir", d + "/f", "--color", "not-a-color")
        self.assert_input_error("fx", "--kinds", "nope", "--out-dir", d + "/fx")
        self.assert_input_error("tile", "brick", "--out", d + "/t.png", "--palette", "no_such_palette")
        self.assert_input_error("recolor", sprite, "--out-dir", d + "/r")
        self.assert_input_error("export", sprite, "--out-dir", d + "/e", "--formats", "unity",
                                "--pixels-per-unit", "99999")
        self.assert_input_error("maps", sprite, "--out-dir", d + "/m", "--emissive", "bogus-token")
        self.assert_input_error("init", d + "/p", "--template", "nope")
        self.assert_input_error("init", d + "/p", "--template", "platformer", "--default-palette", PALETTE)

    def test_init_config_conflict_is_an_input_error_with_extras(self) -> None:
        root = str(self.dir / "p")
        self.assertEqual(run_cli("init", root, "--name", "one")[0], 0)
        err = self.assert_input_error("init", root, "--name", "two")
        self.assertTrue(err["path"].endswith("mode8.toml"))
        self.assertEqual(err["conflicts"]["--name"]["given"], "two")

    def test_usage_errors_exit_2(self) -> None:
        code, doc = run_cli("export")
        self.assertEqual(code, 2)
        self.assertEqual(doc["error"]["type"], "UsageError")

    def test_runtime_failures_exit_3(self) -> None:
        d = self.dir
        root = str(d / "p")
        run_cli("init", root)
        run_cli("import", _png(d / "s.png"), "--project-root", root, "--name", "hero")
        err = self.assert_runtime_error("layers", "add", "--project-root", root, "--asset", "hero",
                                        "--expected-sha256", "0" * 64, type="ConflictError")
        self.assertIs(err["conflict"], True)
        self.assertEqual(err["expected_sha256"], "0" * 64)
        self.assertEqual(len(err["actual_sha256"]), 64)
        self.assertIn("path", err)
        (Path(root) / "mode8.toml").write_text('version = 999\nname = "future"\n', encoding="utf-8")
        err = self.assert_runtime_error("layers", "list", "--project-root", root, "--asset", "hero",
                                        type="ProjectVersionError")
        self.assertEqual(err["project_version"], 999)


# --------------------------------------------------------------------------------------------- MCP

class TestMcpEnvelope(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_input_errors_and_unknown_arguments(self) -> None:
        report, _, is_error = mcp_server.call_tool_sync("mode8_font", {"out_dir": str(self.dir), "scale": 99})
        self.assertTrue(is_error)
        self.assertEqual(report["error"]["type"], "InputError")
        self.assertEqual(report["tool"], "mode8_font")
        report, _, is_error = mcp_server.call_tool_sync("mode8_font", {"out_dir": str(self.dir), "format": "png"})
        self.assertTrue(is_error)
        self.assertEqual(report["error"]["type"], "InputError")
        self.assertIn("format", report["error"]["msg"])
        report, _, is_error = mcp_server.call_tool_sync("mode8_font", {"out_dir": str(self.dir)})
        self.assertFalse(is_error)
        self.assertIs(report["ok"], True)

    def test_conflict_extras_match_the_cli(self) -> None:
        from mode8.project import init_project

        root = self.dir / "p"
        init_project(root)
        mcp_server.call_tool_sync("mode8_project_create_asset", {"project_root": str(root), "name": "hero"})
        img = _png(self.dir / "s.png", size=(32, 36))
        report, _, is_error = mcp_server.call_tool_sync("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": img, "expected_sha256": "0" * 64})
        self.assertTrue(is_error)
        err = report["error"]
        self.assertEqual(err["type"], "ConflictError")
        self.assertIs(err["conflict"], True)
        self.assertEqual(set(err) >= {"path", "expected_sha256", "actual_sha256"}, True)


# --------------------------------------------------------------------------------------------- (c)

TOKEN = "contract-token-0123456789"
H = {"X-Mode8-Token": TOKEN}


@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
class TestStudioErrorEnvelope(unittest.TestCase):
    def setUp(self) -> None:
        from mode8.project import init_project

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="contract")
        self.app = create_app(self.root, allowed_hosts=["testserver"], token=TOKEN, enable_watcher=False)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.assertEqual(self.client.post("/api/assets", headers=H, json={"name": "hero"}).status_code, 201)

    def tearDown(self) -> None:
        studio: Studio = self.app.state.studio
        studio.jobs.shutdown(wait=True)
        self.client.close()
        self._tmp.cleanup()

    def assert_error(self, response, status: int, type: str | None = None) -> dict:
        self.assertEqual(response.status_code, status, response.text)
        body = response.json()
        self.assertIs(body["ok"], False)
        self.assertIsInstance(body["error"], dict, body)
        self.assertIsInstance(body["error"]["type"], str)
        self.assertIsInstance(body["error"]["msg"], str)
        if type is not None:
            self.assertEqual(body["error"]["type"], type)
        return body["error"]

    def test_400_input_error(self) -> None:
        self.assert_error(self.client.post("/api/assets", headers=H, json={"name": "x", "archetype": "dragon"}),
                          400, "InputError")
        self.assert_error(self.client.post("/api/assets/hero/export", headers=H, json={"formats": ["bogus"]}),
                          400, "InputError")
        self.assert_error(self.client.post("/api/assets/hero/export", headers=H, json={"fps": "fast"}),
                          400, "InputError")
        self.assert_error(self.client.post("/api/assets", headers=H, content=b"{not json"), 400, "InputError")

    def test_401_403_404(self) -> None:
        self.assert_error(self.client.get("/api/info"), 401, "AuthError")
        self.assert_error(self.client.get("/api/info", headers={**H, "Host": "evil.example"}), 403, "ForbiddenError")
        self.assert_error(self.client.get("/api/assets/ghost", headers=H), 404)
        self.assert_error(self.client.get("/api/no-such-route", headers=H), 404, "NotFoundError")

    def test_409_conflict_and_layered(self) -> None:
        err = self.assert_error(self.client.post("/api/assets", headers=H, json={"name": "hero"}), 409)
        self.assertEqual(err["type"], "AssetExistsError")
        r = self.client.post("/api/assets/hero/outline", headers=H, json={"expected_sha256": "0" * 64})
        err = self.assert_error(r, 409, "ConflictError")
        self.assertIs(err["conflict"], True)
        self.assertEqual(err["expected_sha256"], "0" * 64)
        self.assertEqual(len(err["actual_sha256"]), 64)
        self.assertIn("path", err)
        self.assertNotIn("expected_hash", json.dumps(r.json()))
        self.assertEqual(self.client.post("/api/assets/hero/layers", headers=H, json={}).status_code, 200)
        err = self.assert_error(self.client.post("/api/assets/hero/outline", headers=H, json={}), 409,
                                "LayeredAssetError")
        self.assertIs(err["layered"], True)
        self.assertGreaterEqual(err["layer_count"], 1)

    def test_500_unexpected(self) -> None:
        with mock.patch.object(Studio, "list_palettes", side_effect=RuntimeError("boom")):
            err = self.assert_error(self.client.get("/api/palettes", headers=H), 500, "RuntimeError")
        self.assertEqual(err["msg"], "boom")

    def test_success_bodies_carry_ok_true(self) -> None:
        for path in ("/api/info", "/api/assets", "/api/palettes", "/api/jobs", "/api/assets/hero"):
            with self.subTest(path=path):
                body = self.client.get(path, headers=H).json()
                self.assertIs(body["ok"], True)
        info = self.client.get("/api/info", headers=H).json()
        self.assertIn("config", info)
        self.assertNotIn("project", info)


# --------------------------------------------------------------------------------------------- (e)

def _types(doc: dict) -> dict[str, type]:
    return {k: type(v) for k, v in doc.items() if v is not None}


class TestReportKeyTypes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def assert_stable(self, reports: list[dict], what: str) -> None:
        seen: dict[str, type] = {}
        for i, rep in enumerate(reports):
            for key, t in _types(rep).items():
                with self.subTest(what=what, key=key, invocation=i):
                    self.assertEqual(seen.setdefault(key, t), t, f"{what}: {key!r} changed type")

    def test_ui_report_keys(self) -> None:
        d = self.dir
        reps = [run_cli("ui", "--kinds", "panel,button", "--out-dir", str(d / "a"), "--palette", PALETTE)[1],
                run_cli("ui", "--kinds", "panel", "--out-dir", str(d / "b"), "--formats", "json")[1],
                run_cli("ui", "--kinds", "health_bar", "--out-dir", str(d / "c"), "--formats", "png",
                        "--sheet", str(d / "c.png"))[1]]
        reps.append(run_cli("ui", "--kinds", "panel", "--out-dir", str(d / "d"), "--source",
                            str(d / "a" / "ui_panel.png"), "--margins", "4,4,4,4")[1])
        for rep in reps:
            self.assertIs(rep["ok"], True, rep)
            self.assertNotIn("png", rep)
            self.assertTrue(all(isinstance(v, str) for v in rep["pieces"].values()), rep["pieces"])
            self.assertIsInstance(rep["piece_meta"], dict)
        self.assertIsNone(reps[0]["source"])
        self.assertEqual(reps[1]["pieces"], {})
        self.assertEqual(set(reps[3]["source"]), {"path", "copied"})
        self.assertEqual(set(reps[3]["pieces"]), {"panel"})
        self.assert_stable(reps, "ui")
        manifest = json.loads((d / "a" / "ui_ui.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["format"], "mode8-ui-kit")
        self.assertIsInstance(manifest["format_version"], int)
        self.assertIsInstance(manifest["mode8_version"], str)
        self.assertNotIn("app", manifest)
        self.assertNotIn("version", manifest)

    def test_font_report_keys(self) -> None:
        d = self.dir
        reps = [run_cli("font", "--out-dir", str(d / "a"))[1],
                run_cli("font", "--out-dir", str(d / "b"), "--formats", "json")[1],
                run_cli("font", "--out-dir", str(d / "c"), "--formats", "fnt", "--scale", "2")[1]]
        for rep in reps:
            self.assertIs(rep["ok"], True, rep)
        self.assertIsInstance(reps[0]["png"], str)
        self.assert_stable(reps, "font")
        manifest = json.loads((d / "a" / "font_font.json").read_text(encoding="utf-8"))
        self.assertIsInstance(manifest["format_version"], int)
        self.assertIsInstance(manifest["mode8_version"], str)
        self.assertEqual(manifest["atlas_size"], reps[0]["atlas_size"])
        for key in ("version", "atlas_w", "atlas_h"):
            self.assertNotIn(key, manifest)

    def test_export_report_keys_and_engine_roles(self) -> None:
        d = self.dir
        frames = d / "frames"
        from mode8.pixelize import load_palette, resolve_palette

        color = tuple(int(v) for v in load_palette(resolve_palette(PALETTE))[1]) + (255,)
        for name in ("idle_0", "idle_1"):
            _png(frames / f"{name}.png", size=(12, 16), color=color)
        roles = {"pixi": {"spritesheet_json"}, "phaser": {"atlas_json", "anims_json"},
                 "css": {"stylesheet", "demo_html"}, "love2d": {"module_lua", "runtime_lua"},
                 "indexed": {"png", "hex"}, "unity": {"meta", "controller"}}  # round 2: LOVE runtime, Unity clips
        reps = [run_cli("export", str(frames), "--out-dir", str(d / "a"), "--formats",
                        ",".join(["atlas", "godot", "gif", *roles]), "--palette", PALETTE)[1],
                run_cli("export", str(frames), "--out-dir", str(d / "b"), "--formats", "atlas")[1],
                run_cli("export", str(frames), "--out-dir", str(d / "c"), "--formats", "pixi,css")[1]]
        for rep in reps:
            self.assertIs(rep["ok"], True, rep)
        self.assert_stable(reps, "export")
        full = reps[0]
        for fmt, keys in roles.items():
            with self.subTest(fmt=fmt):
                er = full[fmt]
                file_keys = {k for k, v in er.items() if isinstance(v, str) and v in er["files"]}
                self.assertEqual(file_keys, keys)
                for k in keys:
                    self.assertTrue(os.path.isfile(er[k]), er[k])
        self.assert_stable([full[f] for f in roles], "engine sub-reports")
        self.assert_stable([reps[0]["pixi"], reps[2]["pixi"]], "pixi")


class NoAbbreviationTest(unittest.TestCase):
    """Only documented long-flag names are accepted (argparse prefix matching is off)."""

    def test_flag_prefixes_are_rejected_everywhere(self) -> None:
        from mode8 import cli
        ap = cli._build_parser()
        parsers = [ap]
        while parsers:
            p = parsers.pop()
            self.assertFalse(p.allow_abbrev, p.prog)
            for a in p._actions:
                if isinstance(a, __import__("argparse")._SubParsersAction):
                    parsers.extend(a.choices.values())

    def test_old_format_flag_is_a_usage_error(self) -> None:
        import subprocess, sys, json
        r = subprocess.run([sys.executable, "-m", "mode8.cli", "export", "x", "--out-dir", "y", "--format", "pixi"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["type"], "UsageError")


# ============================================================================================ round 2
# Rule-level checks added by the pre-release contract review: each one enumerates a whole class
# (every command / tool / route / argument) so a new member cannot silently break the rule.

import inspect  # noqa: E402
import re  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

from mode8 import errors as m8errors  # noqa: E402


def _dispatch_branches() -> dict[str, str]:
    """`mode8.cli._dispatch` source per ``if args.cmd == "<cmd>":`` branch."""
    src = inspect.getsource(cli._dispatch)
    parts = re.split(r'\n    if args\.cmd == "([a-z]+)":', src)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        env = {k: v for k, v in os.environ.items() if k != "COMFY_URL"}
        env["COMFY_URL"] = "http://127.0.0.1:9"  # unreachable, fast
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()


class TestCheckCommandsEmitPass(_TmpCase):
    """Every command that can exit 1 emits a top-level boolean ``pass``, and exits 1 iff it is false."""

    def test_every_exit_1_command_reports_pass(self) -> None:
        d = self.dir
        sprite = _png(d / "s.png")
        manifest = d / "cast.json"
        manifest.write_text(json.dumps({"palette": PALETTE, "members": [
            {"name": "a", "archetype": "knight_right", "prompt": "knight"}]}), encoding="utf-8")
        runs = {
            "init": [("init", str(d / "starter"), "--template", "platformer")],
            "cast": [("cast", str(manifest), "--out-dir", str(d / "cast"), "--dry-run")],
            "autotile": [("autotile", "brick", "--out-dir", str(d / "at"), "--palette", PALETTE)],
            "lint": [("lint", sprite), ("lint", sprite, "--palette", PALETTE, "--size", "9x9")],
            "verify": [("verify", "--assets-dir", str(d))],
            "doctor": [("doctor",)],
            "setup": [("setup", "--comfy-dir", str(d / "comfy"), "--dry-run")],
            "ui": [("ui", "--kinds", "panel", "--out-dir", str(d / "ui"), "--palette", PALETTE)],
            "compose": [("compose", "vn", sprite, "--text", "Hi", "--palette", "pc98_16", "--out", str(d / "cv.png"))],
        }
        fake = {"pass": False, "out": str(d / "g.png")}
        with mock.patch.object(cli, "generate_asset", return_value=dict(fake)):
            runs["gen"] = [("gen", "p", "--out", str(d / "g.png"), "--palette", PALETTE, "--draft", sprite)]
            self._check(runs.pop("gen"))
        with mock.patch.object(cli, "inpaint_region", return_value=dict(fake)):
            self._check([("inpaint", sprite, "p", "--mask", sprite, "--palette", PALETTE, "--out", str(d / "i.png"))])
        icons = {"icons": [{"item": "potion", "out": str(d / "ic" / "01_potion.png"), "pass": False}], "pass": False}
        with mock.patch.object(cli, "generate_icon_set", return_value=icons):
            self._check([("icons", "potion", "--out-dir", str(d / "ic"), "--palette", PALETTE)])
        for argvs in runs.values():
            self._check(argvs)
        can_fail = {cmd for cmd, body in _dispatch_branches().items() if "CHECK_FAILED" in body}
        self.assertEqual(can_fail - set(runs) - {"gen", "inpaint", "icons"}, set(),
                         "exit-1 commands without a pass check")
        self.assertIn('"pass": best["cand"]["pass"]', inspect.getsource(__import__("mode8.gen").gen.generate_asset))

    def _check(self, argvs) -> None:
        for argv in argvs:
            with self.subTest(argv=argv):
                code, doc = run_cli(*argv)
                self.assertIn(code, (0, 1), doc)
                self.assertIs(doc["ok"], True)
                self.assertIsInstance(doc.get("pass"), bool, f"mode8 {' '.join(argv)}: no top-level pass")
                self.assertEqual(code, 0 if doc["pass"] else 1, doc)


# Argument dests that name a filesystem path, and how each command treats them.
PATH_DESTS = {"out", "out_dir", "sheet", "overlay", "keep_candidates", "source", "master", "mask", "pins", "draft",
              "ref", "workflow", "manifest", "style_ref", "image", "rig_file", "parts", "inputs", "sprite",
              "animations", "assets_dir", "godot_project", "probe_scene", "godot_bin", "color_map", "image_path",
              "comfy_dir", "directory", "project_root"}
OUTPUT_DESTS = {"out", "out_dir", "sheet", "overlay", "keep_candidates"}  # created, never required to exist
NOT_INPUT_PATHS = {
    ("export", "inputs"): "also takes a glob / file prefix; export_sprites reports a NotFound / InputError (exit 2)",
    ("autotile", "source"): "a tile PNG *or* a tile kind name; export_autotile checks it",
    ("init", "directory"): "created", ("studio", "directory"): "created (auto-initialized)",
    ("import", "project_root"): "auto-initialized",
    ("setup", "comfy_dir"): "created on download", ("verify", "probe_scene"): "a path inside --godot-project",
    ("verify", "godot_bin"): "an executable name or path (a missing one is reported in the verify report)",
    ("aseprite export", "project_root"): "checked by Mode8Project (NotFoundError, exit 2)",
    **{(f"layers {a}", "project_root"): "checked by Mode8Project (NotFoundError, exit 2)"
       for a in ("list", "add", "set", "delete", "reorder", "merge-down", "flatten")},
}
FILL = {"file": "@sprite", "dir": "@dir", "path": "@sprite"}
CLI_BASE = {
    "draft": ["draft", "--size", "64x72", "--out", "@out"],
    "gen": ["gen", "p", "--out", "@out", "--palette", PALETTE],
    "inpaint": ["inpaint", "@master", "p", "--mask", "@mask", "--palette", PALETTE, "--out", "@out"],
    "cast": ["cast", "@manifest", "--out-dir", "@od"],
    "parts": ["parts", "@image", "--out", "@out"],
    "anim": ["anim", "@master", "--out-dir", "@od", "--rig", "humanoid"],
    "tile": ["tile", "hud_portrait", "--out", "@out"],
    "aseprite export": ["aseprite", "export", "@inputs", "--out", "@ase"],
    "aseprite import": ["aseprite", "import", "@source", "--out-dir", "@od"],
    "lint": ["lint", "@sprite"],
    "pixelize": ["pixelize", "@source", "--out", "@out"],
    "export": ["export", "@sprite", "--out-dir", "@od"],
    "ui": ["ui", "--out-dir", "@od"],
    "import": ["import", "@source", "--name", "x", "--project-root", "@od"],
    "maps": ["maps", "@inputs", "--out-dir", "@od"],
    "recolor": ["recolor", "@inputs", "--out-dir", "@od", "--target-palette", PALETTE],
    "fx": ["fx", "--kinds", "hitflash", "--out-dir", "@od"],
    "compose vn": ["compose", "vn", "@backdrop", "--out", "@out"],
    "compose iso": ["compose", "iso", "@spec", "--out", "@out"],
    "verify": ["verify"],
    "layers add": ["layers", "add", "--project-root", "@dir", "--asset", "x"],
    "layers set": ["layers", "set", "--project-root", "@dir", "--asset", "x", "--layer-id", "base"],
}


class TestMissingInputPaths(_TmpCase):
    """Every user-supplied missing input path is a NotFoundError (an InputError): CLI exit 2, MCP NotFoundError."""

    def _values(self) -> dict[str, str]:
        d = self.dir
        return {"@sprite": _png(d / "s.png"), "@dir": str(d), "@out": str(d / "o.png"), "@od": str(d / "od"),
                "@ase": str(d / "o.aseprite")}

    def test_every_path_argument_is_classified(self) -> None:
        for cmd, parser in _commands(cli._build_parser()).items():
            for action in parser._actions:
                if action.dest not in PATH_DESTS or action.dest in OUTPUT_DESTS:
                    continue
                with self.subTest(cmd=cmd, dest=action.dest):
                    classified = action.dest in cli.INPUT_PATHS.get(cmd, {}) or (cmd, action.dest) in NOT_INPUT_PATHS
                    self.assertTrue(classified, f"`mode8 {cmd}` {action.dest}: add it to cli.INPUT_PATHS (or to "
                                    "NOT_INPUT_PATHS here, with the reason)")
        for cmd, dests in cli.INPUT_PATHS.items():
            self.assertIn(cmd, CLI_BASE, f"CLI_BASE needs a minimal command line for `mode8 {cmd}`")

    def test_every_cli_input_path_missing_is_exit_2(self) -> None:
        values = self._values()
        missing = str(self.dir / "does-not-exist.png")
        parsers = _commands(cli._build_parser())
        for cmd, dests in cli.INPUT_PATHS.items():
            for dest, kind in dests.items():
                with self.subTest(cmd=cmd, dest=dest):
                    action = next(a for a in parsers[cmd]._actions if a.dest == dest)
                    argv = [missing if tok == f"@{dest}" else tok for tok in CLI_BASE[cmd]]
                    argv = [values.get(tok) or (values[FILL[cli.INPUT_PATHS[cmd].get(tok[1:], "file")]]
                                                if tok.startswith("@") else tok) for tok in argv]
                    if action.option_strings:
                        argv += [action.option_strings[-1], missing]
                    code, doc = run_cli(*argv)
                    self.assertEqual(code, 2, f"mode8 {' '.join(argv)}: {doc}")
                    self.assertEqual(doc["error"]["type"], "NotFoundError", doc)
                    self.assertEqual(doc["error"]["path"], missing)

    def test_library_checked_inputs_and_projects_are_exit_2(self) -> None:
        d = str(self.dir)
        for argv in (("export", d + "/nope", "--out-dir", d + "/e"),
                     ("autotile", d + "/nope.png", "--out-dir", d + "/a"),
                     ("layers", "list", "--project-root", d + "/nowhere", "--asset", "x"),
                     ("layers", "list", "--project-root", d, "--asset", "x"),
                     ("aseprite", "export", "--project-root", d + "/nowhere", "--asset", "x", "--out", d + "/x.ase")):
            with self.subTest(argv=argv):
                code, doc = run_cli(*argv)
                self.assertEqual(code, 2, doc)
                self.assertTrue(issubclass(getattr(m8errors, doc["error"]["type"], ValueError), m8errors.InputError),
                                doc)

    def test_malformed_inputs_and_outputs_are_exit_2(self) -> None:
        d = self.dir
        sprite = _png(d / "s.png")
        (d / "bad.json").write_text("{nope", encoding="utf-8")
        (d / "bad.png").write_bytes(b"not a png")
        (d / "dir").mkdir()
        for argv in (("recolor", sprite, "--out-dir", str(d / "r"), "--color-map", str(d / "bad.json")),
                     ("export", sprite, "--out-dir", str(d / "e"), "--animations", str(d / "bad.json")),
                     ("lint", str(d / "bad.png")), ("parts", str(d / "bad.png"), "--out", str(d / "p.png")),
                     ("tile", "brick", "--out", str(d / "t.txt")),
                     ("draft", "knight_right", "--out", str(d / "dir")),
                     ("pixelize", sprite, "--out", str(d / "dir"))):
            with self.subTest(argv=argv):
                code, doc = run_cli(*argv)
                self.assertEqual(code, 2, doc)
                self.assertEqual(doc["error"]["type"], "InputError", doc)

    def test_every_mcp_input_path_missing_is_not_found(self) -> None:
        from mode8.project import init_project

        d = self.dir
        root = d / "proj"
        init_project(root)
        sprite = _png(d / "s.png")
        base = {
            "mode8_draft": {"out": str(d / "dr.png"), "size": "64x72"},
            "mode8_gen": {"prompt": "p", "out": str(d / "g.png"), "palette": PALETTE},
            "mode8_inpaint": {"master": sprite, "mask": sprite, "prompt": "p", "palette": PALETTE,
                              "out": str(d / "i.png")},
            "mode8_anim": {"master": sprite, "out_dir": str(d / "a"), "rig": "humanoid"},
            "mode8_tile": {"kind": "hud_portrait", "out": str(d / "t.png")},
            "mode8_export": {"inputs": sprite, "out_dir": str(d / "e")},
            "mode8_maps": {"inputs": sprite, "out_dir": str(d / "m")},
            "mode8_import": {"source": sprite, "project_root": str(root), "name": "x"},
            "mode8_lint": {"sprite": sprite},
            "mode8_pixelize": {"source": sprite, "out": str(d / "p.png")},
            "mode8_verify": {"assets_dir": str(d)},
            "mode8_check_animation": {"frames": str(d)},
            "mode8_recolor": {"inputs": sprite, "out_dir": str(d / "r"), "target_palette": PALETTE},
            "mode8_fx": {"kinds": "hitflash", "out_dir": str(d / "f")},
            "mode8_ui": {"out_dir": str(d / "u")},
            "mode8_compose_vn": {"backdrop": sprite, "out": str(d / "cvn.png")},
            "mode8_compose_iso": {"spec": sprite, "out": str(d / "ciso.png")},
            "mode8_project_save_master": {"project_root": str(root), "asset": "x", "image_path": sprite},
            "mode8_project_save_override": {"project_root": str(root), "asset": "x", "frame": "f",
                                            "image_path": sprite},
            "mode8_project_save_layer": {"project_root": str(root), "asset": "x", "image_path": sprite},
        }
        specs = mcp_server._tool_specs()
        for tool, spec in specs.items():  # every path-named parameter is classified
            for param in spec["schema"]["properties"]:
                if param in PATH_DESTS - OUTPUT_DESTS - {"project_root"} or param in ("frames", "rig_file", "ref"):
                    if (tool, param) in {("mode8_anim", "frames"), ("mode8_export", "inputs"),
                                         ("mode8_export", "animations"), ("mode8_verify", "probe_scene"),
                                         ("mode8_recolor", "color_map"), ("mode8_autotile", "source")}:
                        # anim frames = names; export inputs also take globs / prefixes; animations / color_map
                        # are objects (or JSON text); probe_scene is a path inside godot_project; autotile source
                        # is a tile PNG or a tile kind / transition (autotile_source_error: NotFoundError for a
                        # missing path, tested in test_cli_r2)
                        continue
                    with self.subTest(tool=tool, param=param):
                        self.assertIn(param, mcp_server.INPUT_PATHS.get(tool, {}))
        missing = str(d / "does-not-exist.png")
        for tool, params in mcp_server.INPUT_PATHS.items():
            for param in params:
                with self.subTest(tool=tool, param=param):
                    report, _, is_error = mcp_server.call_tool_sync(tool, {**base[tool], param: missing})
                    self.assertTrue(is_error, report)
                    self.assertEqual(report["error"]["type"], "NotFoundError", report)
                    self.assertEqual(report["error"]["path"], missing)


_WRONG = {"object": {"zz_bad": 1}, "boolean": True, "array": [["zz"]], "number": 3.25, "string": "zz-bad"}


def _schema_types(schema: dict) -> set[str]:
    if "anyOf" in schema:
        return set().union(*(_schema_types(s) for s in schema["anyOf"]))
    t = schema.get("type")
    return set(t if isinstance(t, list) else [t]) if t else set(_WRONG)


def _valid(schema: dict):
    if "enum" in schema:
        return next(v for v in schema["enum"] if v is not None)
    if "anyOf" in schema:
        return _valid(schema["anyOf"][0])
    t = schema.get("type")
    t = (t[0] if isinstance(t, list) else t) or "string"
    return {"string": "x", "integer": max(1, schema.get("minimum", 1)), "number": 1.0, "boolean": False,
            "array": ["x"], "object": {}}[t]


class TestMcpArgumentValidation(unittest.TestCase):
    """Every MCP tool rejects a wrong-typed argument with an InputError naming the parameter."""

    def test_every_parameter_rejects_a_wrong_type(self) -> None:
        for tool, spec in mcp_server._tool_specs().items():
            schema = spec["schema"]
            required = {k: _valid(schema["properties"][k]) for k in schema.get("required", [])}
            for param, pschema in schema["properties"].items():
                allowed = _schema_types(pschema)
                if "integer" in allowed:
                    allowed.add("number_int")
                wrong = next(t for t in ("object", "boolean", "array", "number", "string") if t not in allowed
                             and not (t == "number" and "number" in allowed))
                with self.subTest(tool=tool, param=param, wrong=wrong):
                    report, _, is_error = mcp_server.call_tool_sync(tool, {**required, param: _WRONG[wrong]})
                    self.assertTrue(is_error, report)
                    self.assertEqual(report["error"]["type"], "InputError", report)
                    self.assertEqual(report["error"]["param"], param, report)

    def test_ranges_and_enums(self) -> None:
        for tool, args, param in (("mode8_fx", {"kinds": "sparkle", "out_dir": "/tmp/x", "frame_count": 0}, "frame_count"),
                                  ("mode8_draft", {"archetype": "knight_right", "out": "/tmp/x.png", "size": [0, 0]},
                                   "size"),
                                  ("mode8_draft", {"archetype": "dragon", "out": "/tmp/x.png"}, "archetype"),
                                  ("mode8_font", {"out_dir": "/tmp/x", "scale": 2.5}, "scale")):
            with self.subTest(tool=tool, param=param):
                report, _, is_error = mcp_server.call_tool_sync(tool, args)
                self.assertTrue(is_error)
                self.assertEqual((report["error"]["type"], report["error"]["param"]), ("InputError", param), report)

    def test_unknown_tool_and_resources(self) -> None:
        report, _, is_error = mcp_server.call_tool_sync("mode8_nope", {})
        self.assertTrue(is_error)
        self.assertEqual(report["error"]["type"], "UnknownToolError")
        for uri in mcp_server.RESOURCES:
            with self.subTest(uri=uri):
                doc = json.loads(mcp_server.read_resource_json(uri))
                self.assertIs(doc["ok"], True)
        self.assertIsInstance(json.loads(mcp_server.read_resource_json("mode8://palettes"))["palettes"], list)


class TestUnifiedNames(_TmpCase):
    """One name per concept across CLI / MCP / Studio / Python (round-2 renames)."""

    def test_layer_actions_and_master_hash(self) -> None:
        from mode8.project import init_project

        root = self.dir / "p"
        init_project(root)
        run_cli("import", _png(self.dir / "s.png"), "--project-root", str(root), "--name", "hero")
        r = str(root)
        common = ("--project-root", r, "--asset", "hero")
        listed = run_cli("layers", "list", *common)[1]
        mcp_listed, _, _ = mcp_server.call_tool_sync("mode8_project_layers", {"project_root": r, "asset": "hero"})
        self.assertEqual(set(listed) - {"ok"}, set(mcp_listed) - {"ok", "tool"})
        self.assertIn("master_sha256", listed)
        self.assertNotIn("sha256", listed)
        actions = {}
        actions["add"] = run_cli("layers", "add", *common, "--layer-id", "top")[1]["action"]
        actions["reorder"] = run_cli("layers", "reorder", *common, "--order", "top,base")[1]["action"]
        actions["merge-down"] = run_cli("layers", "merge-down", *common, "--layer-id", "base")[1]["action"]
        run_cli("layers", "add", *common, "--layer-id", "x2")
        actions["delete"] = run_cli("layers", "delete", *common, "--layer-id", "x2")[1]["action"]
        actions["flatten"] = run_cli("layers", "flatten", *common)[1]["action"]
        self.assertEqual(actions, {"add": "add", "reorder": "reorder", "merge-down": "merge_down", "delete": "delete",
                                   "flatten": "flatten"})
        for a in ("reorder", "merge_down", "delete", "flatten"):
            self.assertIn(a, mcp_server.LAYER_ACTIONS)

    def test_one_output_name_rule_and_empty_formats(self) -> None:
        d = self.dir
        sprite = _png(d / "s.png")
        for argv in (("autotile", "brick", "--out-dir", str(d / "a"), "--name", "a/b"),
                     ("recolor", sprite, "--out-dir", str(d / "r"), "--target-palette", PALETTE, "--name", "a/b"),
                     ("export", sprite, "--out-dir", str(d / "e"), "--name", "a b"),
                     ("ui", "--out-dir", str(d / "u"), "--name", "../x"),
                     ("export", sprite, "--out-dir", str(d / "e"), "--formats", ""),
                     ("ui", "--out-dir", str(d / "u"), "--formats", ","),
                     ("font", "--out-dir", str(d / "f"), "--formats", ""),
                     ("autotile", "brick", "--out-dir", str(d / "a"), "--formats", "")):
            with self.subTest(argv=argv):
                code, doc = run_cli(*argv)
                self.assertEqual((code, doc["error"]["type"]), (2, "InputError"), doc)
        for tool, args in (("mode8_recolor", {"inputs": sprite, "out_dir": str(d / "r"), "target_palette": PALETTE,
                                              "name": "a/b"}),
                           ("mode8_export", {"inputs": sprite, "out_dir": str(d / "e"), "formats": []}),
                           ("mode8_font", {"out_dir": str(d / "f"), "formats": ""})):
            with self.subTest(tool=tool):
                report, _, is_error = mcp_server.call_tool_sync(tool, args)
                self.assertTrue(is_error)
                self.assertEqual(report["error"]["type"], "InputError")

    def test_doctor_pass_and_failure_on_cli_and_mcp(self) -> None:
        code, doc = run_cli("doctor")
        report, _, _ = mcp_server.call_tool_sync("mode8_doctor", {})
        for rep in (doc, report):
            self.assertIs(rep["pass"], False)
            self.assertNotIn("ready", rep)
            self.assertNotIn("error", rep)
            self.assertEqual(set(rep["failure"]), {"type", "msg"})
        self.assertEqual(code, 1)

    def test_python_api_palette_and_keywords(self) -> None:
        import mode8

        im, _, meta = mode8.generate_tile_image("brick", palette=PALETTE)
        self.assertIs(mode8.lint_image(im, palette=PALETTE)["pass"], True)
        self.assertIs(mode8.lint_image(im, palette=PALETTE, draft=im)["pass"], True)
        for pal in (PALETTE, ["#ff0000", "#00ff00"], [[255, 0, 0], [0, 255, 0]]):
            with self.subTest(pal=pal):
                _, info = mode8.pixelize_image(im, palette=pal)
                self.assertGreaterEqual(info["palette_colors"], 2)
        with self.assertRaises(mode8.InputError):
            mode8.generate_tile_image("brick", palette="no_such_palette")
        expect = {
            mode8.init_project: {"project_root"}, mode8.scaffold_project: {"project_root"},
            mode8.import_to_project: {"source", "project_root", "name"},
            mode8.generate_fx: {"source", "frame_count"}, mode8.generate_tile_image: {"source", "palette"},
            mode8.lint_image: {"draft", "key_color"}, mode8.pixelize_image: {"key_color", "key_tol", "palette"},
            mode8.Mode8Project.save_master: {"name", "image"}, mode8.Mode8Project.undo: {"name"},
            mode8.Mode8Project.redo: {"name"}, mode8.Mode8Project.history: {"name"},
            mode8.Mode8Project.can_undo: {"name"}, mode8.Mode8Project.can_redo: {"name"},
        }
        banned = {"root", "src", "src_image", "draft_image", "key", "asset", "frames", "palette_path",
                  "palette_name"}
        self.assertNotIn("im", inspect.signature(mode8.Mode8Project.save_master).parameters)
        for fn, names in expect.items():
            with self.subTest(fn=fn.__qualname__):
                params = set(inspect.signature(fn).parameters)
                self.assertLessEqual(names, params)
                self.assertFalse(banned & params, banned & params)

    def test_undo_errors_are_one_type(self) -> None:
        from mode8.project import Mode8Project, init_project

        root = self.dir / "p"
        init_project(root)
        mcp_server.call_tool_sync("mode8_project_create_asset", {"project_root": str(root), "name": "hero"})
        report, _, _ = mcp_server.call_tool_sync("mode8_project_redo", {"project_root": str(root), "asset": "hero"})
        self.assertEqual(report["error"]["type"], "NothingToRedoError")
        self.assertEqual(report["error"]["can_redo"], False)
        mcp_server.call_tool_sync("mode8_project_undo", {"project_root": str(root), "asset": "hero"})
        report, _, _ = mcp_server.call_tool_sync("mode8_project_undo", {"project_root": str(root), "asset": "hero"})
        self.assertEqual(report["error"]["type"], "NothingToUndoError")
        with self.assertRaises(m8errors.NothingToUndoError):
            Mode8Project(root).undo("hero")
        self.assertTrue(issubclass(m8errors.NothingToUndoError, m8errors.InputError))
        self.assertTrue(issubclass(m8errors.NotFoundError, m8errors.InputError))


@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
class TestStudioRouteEnvelopes(unittest.TestCase):
    """Every Studio route answers 405 / 413 / 415 / malformed / unknown-field requests with the envelope."""

    def setUp(self) -> None:
        from mode8.project import init_project

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="contract")
        from mode8.studio import app as studio_app

        # Small caps so the 413 checks need no huge bodies.
        with mock.patch.object(studio_app, "MAX_BODY_BYTES", 200_000), \
                mock.patch.object(studio_app, "MAX_IMAGE_BODY_BYTES", 400_000):
            self.app = create_app(self.root, allowed_hosts=["testserver"], token=TOKEN, enable_watcher=False)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.assertEqual(self.client.post("/api/assets", headers=H, json={"name": "hero"}).status_code, 201)
        self.routes = [r for r in self.app.routes if type(r).__name__ == "Route"]

    def tearDown(self) -> None:
        self.app.state.studio.jobs.shutdown(wait=True)
        self.client.close()
        self._tmp.cleanup()

    @staticmethod
    def _path(path: str) -> str:
        return (path.replace("{name}", "hero").replace("{kind}", "master").replace("{layer_id}", "base")
                .replace("{job_id}", "job0").replace("{index:int}", "1").replace("{filename}", "x.png"))

    def assert_envelope(self, r, status: int, type: str | None = None) -> dict:
        self.assertEqual(r.status_code, status, r.text[:300])
        self.assertIn("application/json", r.headers.get("content-type", ""))
        body = r.json()
        self.assertIs(body["ok"], False)
        self.assertEqual(set(body["error"]) >= {"type", "msg"}, True, body)
        self.assertNotIn("Traceback", r.text)
        if type is not None:
            self.assertEqual(body["error"]["type"], type, body)
        return body["error"]

    def test_wrong_method_is_405(self) -> None:
        for path in sorted({r.path for r in self.routes}):
            concrete = self._path(path)
            # every method some route matching this concrete path serves (parametric routes overlap)
            methods = set().union(*(r.methods or set() for r in self.routes if r.path_regex.match(concrete)))
            wrong = next((m for m in ("DELETE", "PATCH", "PUT", "POST") if m not in methods), None)
            if wrong is None:
                continue
            with self.subTest(path=path, method=wrong):
                self.assert_envelope(self.client.request(wrong, self._path(path), headers=H), 405,
                                     "MethodNotAllowedError")

    def test_mutating_routes_refuse_bad_bodies(self) -> None:
        bad_bodies = {
            "malformed": (b"{nope", "application/json", 400, "InputError"),
            "invalid utf-8": (b'{"name": "\xff"}', "application/json", 400, "InputError"),
            "deep nesting": (b"[" * 100000, "application/json", 400, "InputError"),
            "huge int": (b'{"n": ' + b"9" * 5000 + b"}", "application/json", 400, "InputError"),
            "not an object": (b"[1, 2]", "application/json", 400, "InputError"),
            "text/plain": (b'{"name": "x"}', "text/plain", 415, "UnsupportedMediaTypeError"),
        }
        for r in self.routes:
            for method in sorted((r.methods or set()) & {"POST", "PUT", "PATCH", "DELETE"}):
                path = self._path(r.path)
                with self.subTest(route=f"{method} {r.path}", case="unknown field"):
                    if not r.path.endswith("/pixels/{kind}"):
                        self.assertIsNotNone(getattr(r.endpoint, "body_fields", None),
                                             f"{method} {r.path} must declare its body fields")
                    resp = self.client.request(method, path, headers=H, json={"zz_unknown_field": 1})
                    err = self.assert_envelope(resp, 400, "InputError")
                    self.assertIn("zz_unknown_field", err["msg"])
                for case, (content, ctype, status, etype) in bad_bodies.items():
                    with self.subTest(route=f"{method} {r.path}", case=case):
                        resp = self.client.request(method, path, headers={**H, "Content-Type": ctype}, content=content)
                        self.assert_envelope(resp, status, etype)
                with self.subTest(route=f"{method} {r.path}", case="too large"):
                    cap = r.endpoint.max_body
                    resp = self.client.request(method, path, headers={**H, "Content-Type": "application/json"},
                                               content=b" " * (cap + 1))
                    err = self.assert_envelope(resp, 413, "PayloadTooLargeError")
                    self.assertEqual(err["limit"], cap)

    def test_removed_fields_are_refused(self) -> None:
        sha = self.client.get("/api/assets/hero", headers=H).json()["master_sha256"]
        for method, path, body in (("POST", "/api/assets/hero/outline", {"expected_hash": sha}),
                                   ("POST", "/api/assets/hero/layers", {"above": "base"}),
                                   ("POST", "/api/assets/hero/export", {"format": ["atlas"]}),
                                   ("POST", "/api/palettes/import", {"name": "p", "gpl": "#ff0000"}),
                                   ("PUT", "/api/assets/hero/pixels/master",
                                    {"width": 1, "height": 1, "rgba_b64": "AAAAAA==", "expected_hash": sha})):
            with self.subTest(path=path, body=list(body)):
                self.assert_envelope(self.client.request(method, path, headers=H, json=body), 400, "InputError")

    def test_echoed_values_are_clipped(self) -> None:
        r = self.client.post("/api/assets", headers=H, json={"name": "x" * 3000})
        err = self.assert_envelope(r, 400, "InputError")
        self.assertLess(len(r.text), 1500)
        self.assertLessEqual(len(err["msg"]), m8errors.MAX_ERROR_CHARS + 40)

    def test_export_validation_and_report_shape(self) -> None:
        for body in ({"formats": []}, {"fps": 0}, {"gif_scale": 0}):
            with self.subTest(body=body):
                self.assert_envelope(self.client.post("/api/assets/hero/export", headers=H, json=body), 400,
                                     "InputError")
        rep = self.client.post("/api/assets/hero/export", headers=H,
                               json={"formats": ["atlas", "godot", "gif", "pixi"]}).json()
        cli_rep = run_cli("export", str(self.root / "assets" / "hero" / "master.png"), "--out-dir",
                          str(Path(self._tmp.name) / "cli"), "--name", "hero", "--formats", "atlas,godot,gif,pixi")[1]
        self.assertLessEqual(set(cli_rep) - {"sources", "skipped"}, set(rep))
        self.assertEqual(rep["godot"]["atlas_res_path"], cli_rep["godot"]["atlas_res_path"])
        self.assertIsInstance(rep["files"], list)
        self.assertIsInstance(rep["urls"], dict)
        for key in ("report", "engines", "godot_atlas_res_path"):
            self.assertNotIn(key, rep)

    def test_history_and_undo_match_mcp(self) -> None:
        h = self.client.get("/api/assets/hero/history", headers=H).json()
        m, _, _ = mcp_server.call_tool_sync("mode8_project_history", {"project_root": str(self.root), "asset": "hero"})
        self.assertEqual(set(h) - {"ok"}, set(m) - {"ok", "tool"})
        self.assertEqual(set(h["entries"][0]), set(m["entries"][0]))
        self.client.post("/api/assets/hero/layers", headers=H, json={})
        u = self.client.post("/api/assets/hero/undo", headers=H, json={}).json()
        self.client.post("/api/assets/hero/redo", headers=H, json={})
        mu, _, _ = mcp_server.call_tool_sync("mode8_project_undo", {"project_root": str(self.root), "asset": "hero"})
        self.assertEqual(set(u) - {"ok"}, set(mu) - {"ok", "tool"})
        self.assertEqual(u["action"], "undo")
        self.client.post("/api/assets/hero/undo", headers=H, json={})
        err = self.assert_envelope(self.client.post("/api/assets/hero/undo", headers=H, json={}), 400,
                                   "NothingToUndoError")
        self.assertIs(err["can_undo"], False)

    def test_layer_mutations_report_the_shared_action(self) -> None:
        r = self.client.post("/api/assets/hero/layers", headers=H, json={"layer_id": "top"}).json()
        self.assertEqual(r["action"], "add")
        order = [l["id"] for l in r["layers"]][::-1]
        self.assertEqual(self.client.post("/api/assets/hero/layers/reorder", headers=H,
                                          json={"order": order}).json()["action"], "reorder")
        self.assertEqual(self.client.post("/api/assets/hero/layers/base/merge-down", headers=H,
                                          json={}).json()["action"], "merge_down")
        listed = self.client.get("/api/assets/hero/layers", headers=H).json()
        # BC16: every Studio response with can_undo / can_redo also says what Undo / Redo would do (round 2:
        # and the name a rename's Undo moves the asset back to)
        undo_keys = {"can_undo", "can_redo", "next_undo_op", "next_redo_op", "undo_deletes_asset",
                     "next_undo_label", "next_redo_label", "undo_restores_asset"}
        self.assertEqual(set(listed) - {"ok"}, {"asset", "layered", "layer_count", "layers", "master_sha256"}
                         | undo_keys)
        self.assertEqual(listed["next_undo_op"], "layer_merge")
        self.assertIs(listed["undo_deletes_asset"], False)
        m, _, _ = mcp_server.call_tool_sync("mode8_project_layers", {"project_root": str(self.root), "asset": "hero"})
        self.assertLessEqual(undo_keys, set(m))
        cli_listed = run_cli("layers", "list", "--project-root", str(self.root), "--asset", "hero")[1]
        self.assertEqual(set(cli_listed) - {"ok"}, set(listed) - {"ok"})
        self.assertEqual(cli_listed["next_undo_label"], listed["next_undo_label"])
        self.assert_envelope(self.client.request("DELETE", "/api/assets/hero/layers/ghost", headers=H, json={}), 404,
                             "NotFoundError")

    def test_versions_are_mode8_version(self) -> None:
        for path in ("/api/info", "/source"):
            with self.subTest(path=path):
                body = self.client.get(path, headers=H).json()
                self.assertIs(body["ok"], True)
                self.assertIn("mode8_version", body)
                self.assertNotIn("version", body)
        with self.client.websocket_connect(f"/ws?token={TOKEN}") as ws:
            hello = ws.receive_json()
        self.assertIn("mode8_version", hello)
        self.assertNotIn("version", hello)

    def test_palette_delete_force_is_a_body_boolean(self) -> None:
        self.client.post("/api/palettes/import", headers=H, json={"name": "mine", "text": "#ff0000\n"})
        self.client.post("/api/assets", headers=H, json={"name": "user", "palette": "mine"})
        self.assert_envelope(self.client.request("DELETE", "/api/palettes/mine?force=1", headers=H), 409,
                             "PaletteInUseError")
        self.assert_envelope(self.client.request("DELETE", "/api/palettes/mine", headers=H, json={"force": 1}), 400,
                             "InputError")
        r = self.client.request("DELETE", "/api/palettes/mine", headers=H, json={"force": True})
        self.assertEqual(r.status_code, 200, r.text)

    def test_version_bump_while_running_refuses_writes(self) -> None:
        """P2: the per-instance version check re-reads mode8.toml once it changes."""
        self.assertEqual(self.client.post("/api/assets/hero/layers", headers=H, json={}).status_code, 200)
        cfg = self.root / "mode8.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace("version = 1", "version = 99"), encoding="utf-8")
        for method, path, body in (("POST", "/api/assets/hero/layers", {}), ("POST", "/api/assets/hero/undo", {}),
                                   ("POST", "/api/assets/hero/palette-swap", {"palette": PALETTE})):
            with self.subTest(path=path):
                self.assert_envelope(self.client.request(method, path, headers=H, json=body), 409,
                                     "ProjectVersionError")

    def test_job_objects_have_failure_not_error(self) -> None:
        from mode8.studio.jobs import JobManager

        src = inspect.getsource(JobManager)
        self.assertNotIn('"error":', src)
        self.assertIn('"failure": None', src)


@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette, uvicorn)")
class TestStudioReadyDocument(unittest.TestCase):
    """`mode8 studio` binds before it prints: a ready line, or the error envelope and nothing else."""

    def _run(self, *argv: str, timeout: float = 20.0) -> tuple[int | None, str, subprocess.Popen]:
        proc = subprocess.Popen([sys.executable, "-m", "mode8.cli", "studio", *argv, "--no-browser"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = proc.stdout.readline()
        return proc.poll(), line, proc

    def test_ready_busy_and_out_of_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            _, line, proc = self._run(tmp, "--port", str(port))
            try:
                doc = json.loads(line)
                self.assertIs(doc["ok"], True)
                self.assertEqual(doc["port"], port)
                self.assertIn("mode8_version", doc)
                for gone in ("studio", "version"):
                    self.assertNotIn(gone, doc)
                # the port is held while the server runs: a second studio fails cleanly
                with subprocess.Popen([sys.executable, "-m", "mode8.cli", "studio", tmp, "--port", str(port),
                                       "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True) as second:
                    out, _ = second.communicate(timeout=30)
                self.assertEqual(second.returncode, 3)
                lines = out.strip().splitlines()
                self.assertEqual(len(lines), 1, out)
                self.assertIs(json.loads(lines[0])["ok"], False)
            finally:
                proc.terminate()
                proc.communicate(timeout=30)
            r = subprocess.run([sys.executable, "-m", "mode8.cli", "studio", tmp, "--port", "99999", "--no-browser"],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 2)
            self.assertEqual(json.loads(r.stdout)["error"]["type"], "InputError")


# ============================================================================================ P1
# Output-shape golden: the key sets (recursively, with value types) of every offline CLI success document,
# representative results of every MCP tool callable offline, and every Studio route's happy-path response.
# Regenerate after a reviewed output change with:
#     MODE8_REGEN_GOLDEN=1 .venv/bin/python -m unittest tests.test_contract_v1.TestOutputsGolden

OUTPUTS_GOLDEN = Path(__file__).resolve().parent / "golden" / "outputs_v1.json"
REGEN_ENV = "MODE8_REGEN_GOLDEN"
_SHA_KEY = re.compile(r"^[0-9a-f]{64}$")
_ID_KEY = re.compile(r"^\d{8}T\d{6,}-[0-9a-f]{8}$")


def _label(value) -> str:
    return {dict: "object", list: "list", bool: "bool", int: "int", float: "float", str: "str",
            type(None): "null"}[type(value)]


def _shape(value, tmp: str):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = str(k).replace(tmp, "<tmp>")
            key = "<sha256>" if _SHA_KEY.match(key) else "<entry_id>" if _ID_KEY.match(key) else key
            out[key] = _merge(out[key], _shape(v, tmp)) if key in out else _shape(v, tmp)
        return dict(sorted(out.items()))
    if isinstance(value, list):
        merged = None
        for item in value:
            merged = _shape(item, tmp) if merged is None else _merge(merged, _shape(item, tmp))
        return ["list"] if merged is None else ["list", merged]
    return _label(value)


def _shape_label(shape) -> str:
    return "object" if isinstance(shape, dict) else "list" if isinstance(shape, list) else shape


def _merge(a, b):
    if a == b:
        return a
    if isinstance(a, dict) and isinstance(b, dict):
        return dict(sorted({k: _merge(a[k], b[k]) if k in a and k in b else a.get(k, b.get(k))
                            for k in set(a) | set(b)}.items()))
    if isinstance(a, list) and isinstance(b, list):
        if len(a) == 1 or len(b) == 1:
            return a if len(a) > 1 else b
        return ["list", _merge(a[1], b[1])]
    parts = set(_shape_label(a).split("|")) | set(_shape_label(b).split("|"))
    return "|".join(sorted(parts))


def _flatten(shape, prefix: str = "") -> list[str]:
    if isinstance(shape, dict):
        return [line for k, v in shape.items() for line in _flatten(v, f"{prefix}.{k}" if prefix else k)] or \
            [f"{prefix}: {{}}"]
    if isinstance(shape, list):
        return [f"{prefix}: []"] if len(shape) == 1 else _flatten(shape[1], prefix + "[]")
    return [f"{prefix}: {shape}"]


def _error_keys(doc, path: str = "") -> list[str]:
    """Paths of every ``error`` key in a success document (the name is reserved for the failure envelope)."""
    found = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            here = f"{path}.{k}" if path else str(k)
            if k == "error":
                found.append(here)
            found += _error_keys(v, here)
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            found += _error_keys(v, f"{path}[{i}]")
    return found


MCP_GOLDEN_SKIP = {"mode8_gen": "needs a running ComfyUI", "mode8_inpaint": "needs a running ComfyUI",
                   "mode8_icons": "needs a running ComfyUI"}
STUDIO_GOLDEN_SKIP = {
    ("POST", "/api/jobs/gen"): "needs ComfyUI (a queued job's status / failure race the poller)",
    ("POST", "/api/jobs/inpaint"): "needs ComfyUI", ("GET", "/api/jobs/{job_id}"): "needs a job",
    ("POST", "/api/jobs/animate"): "needs ComfyUI and an archetype asset with a prompt",
    ("POST", "/api/exports/{name}/open"): "opens a desktop file manager",
    ("GET", "/api/jobs/{job_id}/candidate/{index:int}"): "needs a finished job",
    ("POST", "/api/jobs/{job_id}/accept"): "needs a finished job", ("POST", "/api/jobs/{job_id}/cancel"): "needs a job",
    ("POST", "/api/jobs/{job_id}/retry"): "needs a finished job",
    ("GET", "/static/{path}"): "static files", ("GET", "/"): "the HTML page",
}


class _Corpus:
    """Runs the fixture and collects ``{surface: {label: document}}``."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.docs: dict[str, dict[str, object]] = {"cli": {}, "mcp": {}, "studio": {}}

    # ------------------------------------------------------------------ cli
    def cli(self) -> None:
        d = self.tmp / "cli"
        d.mkdir()
        P = PALETTE

        def run(label: str, *argv: str) -> dict:
            code, doc = run_cli(*argv)
            assert code in (0, 1) and doc.get("ok") is True, (label, code, doc)
            self.docs["cli"][label] = doc
            return doc

        root = str(d / "proj")
        run("schema", "schema", "--section", "exit_codes")
        run("init", "init", root)
        run("init --list-templates", "init", "--list-templates")
        run("init --template", "init", str(d / "starter"), "--template", "platformer")
        run("list", "list")
        run("list palettes", "list", "palettes")
        run("list archetypes", "list", "archetypes")
        run("draft", "draft", "knight_right", "--out", str(d / "draft.png"), "--palette", P)
        run("draft --source", "draft", "--source", str(d / "draft.png"), "--size", "32x36", "--out",
            str(d / "draft_src.png"))
        run("draft --pose", "draft", "knight_right", "--pose", "walk_0", "--out", str(d / "draft_walk.png"))
        run("tile", "tile", "brick", "--out", str(d / "brick.png"), "--palette", P)
        run("tile --variants", "tile", "grass", "--variants", "2", "--out", str(d / "grass.png"), "--palette", P)
        run("tile hud_portrait", "tile", "hud_portrait", "--out", str(d / "hud.png"), "--source", str(d / "draft.png"),
            "--palette", P)
        run("tile --shadow", "tile", "tree", "--shadow", "--out", str(d / "tree.png"), "--palette", P)
        sprite = str(d / "brick.png")
        run("lint", "lint", sprite, "--palette", P)
        run("lint --art-type --draft", "lint", str(d / "draft.png"), "--art-type", "sprite", "--draft",
            str(d / "draft.png"))
        run("lint --quality --fix", "lint", str(d / "draft.png"), "--palette", P, "--quality", "--fix", "--out",
            str(d / "fixed.png"))
        run("pixelize", "pixelize", sprite, "--out", str(d / "px.png"), "--size", "8x8", "--colors", "4")
        run("parts", "parts", str(d / "draft.png"), "--out", str(d / "parts.png"), "--overlay", str(d / "ov.png"))
        run("anim", "anim", str(d / "draft.png"), "--rig", "humanoid", "--out-dir", str(d / "anim"), "--frames",
            "idle,walk", "--sheet", str(d / "anim.png"))
        run("anim --parts", "anim", str(d / "draft.png"), "--rig", "humanoid", "--parts", str(d / "parts.png"),
            "--out-dir", str(d / "anim2"), "--frames", "idle")
        run("export", "export", str(d / "anim"), "--out-dir", str(d / "exp"), "--name", "hero")
        run("export all formats", "export", str(d / "anim"), "--out-dir", str(d / "exp_all"), "--name", "hero",
            "--formats", "atlas,godot,gif,godot_scene,normal,emission,pixi,phaser,love2d,css,indexed,unity",
            "--palette", P)
        run("maps", "maps", sprite, "--out-dir", str(d / "maps"))
        run("recolor", "recolor", sprite, "--out-dir", str(d / "rc"), "--target-palette", "nes_bone_knight")
        run("recolor --shader", "recolor", sprite, "--out-dir", str(d / "rc2"), "--target-palette", "nes_bone_knight",
            "--shader")
        run("fx", "fx", "--kinds", "sparkle,hitflash", "--source", str(d / "draft.png"), "--out-dir", str(d / "fx"),
            "--palette", P, "--size", "16x16", "--sheet", str(d / "fx.png"))
        run("ui", "ui", "--kinds", "panel,button", "--out-dir", str(d / "ui"), "--palette", P)
        run("ui --source", "ui", "--kinds", "panel", "--out-dir", str(d / "ui2"), "--source",
            str(d / "ui" / "ui_panel.png"), "--margins", "4,4,4,4")
        run("font", "font", "--out-dir", str(d / "font"))
        bd = d / "bd.png"
        Image.new("RGB", (128, 96), (20, 20, 44)).save(bd)
        run("compose vn", "compose", "vn", str(bd), "--text", "Hello.", "--palette", "pc98_16",
            "--out", str(d / "cvn.png"))
        iso_spec = d / "iso.json"
        iso_spec.write_text(json.dumps({"size": [160, 100], "palette": "isometric_terracotta",
                                        "tiles": {"G": "kind:iso_grass"}, "grid": [["G:0", "G:1"]]}), encoding="utf-8")
        run("compose iso", "compose", "iso", str(iso_spec), "--out", str(d / "ciso.png"))
        run("ui --preview", "ui", "--kinds", "button,checkbox", "--out-dir", str(d / "ui3"), "--palette", P,
            "--preview", str(d / "ui_mock.png"))
        run("autotile", "autotile", "brick", "--out-dir", str(d / "at"), "--palette", P)
        run("autotile side view", "autotile", "ground_top", "--out-dir", str(d / "at2"), "--palette", P,
            "--layout", "blob47")
        run("autotile transition", "autotile", "grass_water", "--out-dir", str(d / "at3"), "--palette", P)
        run("aseprite export", "aseprite", "export", str(d / "anim"), "--out", str(d / "a.aseprite"))
        run("aseprite import", "aseprite", "import", str(d / "a.aseprite"), "--out-dir", str(d / "ase"))
        run("import", "import", str(d / "anim"), "--project-root", root, "--name", "hero")
        with contextlib.chdir(root):  # T5-5: `mode8 export ASSET` inside a project
            run("export ASSET", "export", "hero", "--formats", "atlas")
        run("init --refresh-godot", "init", str(d / "starter"), "--refresh-godot")
        common = ("--project-root", root, "--asset", "hero")
        run("layers list (flat)", "layers", "list", *common)
        run("layers add", "layers", "add", *common, "--layer-id", "top", "--image-path", str(d / "anim" / "draft_idle.png")
            if (d / "anim" / "draft_idle.png").is_file() else str(d / "draft.png"))
        run("layers list", "layers", "list", *common)
        run("layers set", "layers", "set", *common, "--layer-id", "top", "--opacity", "128")
        run("layers reorder", "layers", "reorder", *common, "--order", "top,base")
        run("layers merge-down", "layers", "merge-down", *common, "--layer-id", "base")
        run("layers add 2", "layers", "add", *common, "--layer-id", "extra")
        run("aseprite export --layered", "aseprite", "export", *common[:4], "--layered", "--out", str(d / "l.aseprite"))
        run("layers delete", "layers", "delete", *common, "--layer-id", "extra")
        run("layers flatten", "layers", "flatten", *common)
        run("verify", "verify", "--assets-dir", str(d / "anim"), "--check-anim", "--include-root", "--quality")
        run("doctor", "doctor")
        run("setup", "setup", "--comfy-dir", str(d / "comfy"), "--dry-run")
        run("skill", "skill")
        run("skill --install", "skill", "--install", "claude", "--dir", str(d / "skill-proj"))
        run("skill --mcp-config", "skill", "--mcp-config", "all")
        manifest = d / "cast.json"
        manifest.write_text(json.dumps({"palette": P, "members": [
            {"name": "a", "archetype": "knight_right", "prompt": "knight"}]}), encoding="utf-8")
        run("cast --dry-run", "cast", str(manifest), "--out-dir", str(d / "cast"), "--dry-run")

    # ------------------------------------------------------------------ mcp
    def mcp(self) -> None:
        d = self.tmp / "mcp"
        d.mkdir()
        P = PALETTE

        def call(label: str, tool: str, **args) -> dict:
            report, _, is_error = mcp_server.call_tool_sync(tool, args)
            assert not is_error, (label, report)
            self.docs["mcp"][label] = json.loads(json.dumps(mcp_server._jsonable(report)))
            return report

        call("mode8_draft", "mode8_draft", archetype="knight_right", out=str(d / "draft.png"), palette=P)
        call("mode8_draft source", "mode8_draft", source=str(d / "draft.png"), size="32x36",
             out=str(d / "draft_src.png"))
        call("mode8_tile", "mode8_tile", kind="brick", out=str(d / "brick.png"), palette=P)
        call("mode8_autotile", "mode8_autotile", source="grass", out_dir=str(d / "at"), palette=P)
        call("mode8_anim", "mode8_anim", master=str(d / "draft.png"), out_dir=str(d / "anim"), rig="humanoid",
             frames="idle,walk", sheet=str(d / "anim.png"))
        call("mode8_export", "mode8_export", inputs=str(d / "anim"), out_dir=str(d / "exp"), name="hero",
             formats="atlas,godot,gif,pixi,phaser,css,love2d,indexed,unity", palette=P)
        call("mode8_maps", "mode8_maps", inputs=str(d / "brick.png"), out_dir=str(d / "maps"))
        call("mode8_lint", "mode8_lint", sprite=str(d / "draft.png"), palette=P, quality=True)
        call("mode8_pixelize", "mode8_pixelize", source=str(d / "brick.png"), out=str(d / "px.png"), size="8x8",
             colors=4)
        call("mode8_doctor", "mode8_doctor")
        call("mode8_verify", "mode8_verify", assets_dir=str(d / "anim"), check_anim=True, include_root=True)
        call("mode8_check_animation", "mode8_check_animation", frames=str(d / "anim"))
        call("mode8_recolor", "mode8_recolor", inputs=str(d / "brick.png"), out_dir=str(d / "rc"),
             target_palette="nes_bone_knight")
        call("mode8_fx", "mode8_fx", kinds="sparkle", out_dir=str(d / "fx"), palette=P, size=[16, 16])
        call("mode8_ui", "mode8_ui", out_dir=str(d / "ui"), kinds="panel", palette=P)
        call("mode8_font", "mode8_font", out_dir=str(d / "font"))
        bd = d / "bd.png"
        Image.new("RGB", (128, 96), (20, 20, 44)).save(bd)
        call("mode8_compose_vn", "mode8_compose_vn", backdrop=str(bd), text="Hello.", palette="pc98_16",
             out=str(d / "cvn.png"))
        call("mode8_compose_iso", "mode8_compose_iso",
             spec={"size": [160, 100], "palette": "isometric_terracotta",
                   "tiles": {"G": "kind:iso_grass"}, "grid": [["G:0", "G:1"]]},
             out=str(d / "ciso.png"))
        root = str(d / "proj")
        call("mode8_project_init", "mode8_project_init", project_root=str(d / "starter"), template="topdown")
        call("mode8_import", "mode8_import", source=str(d / "anim"), project_root=root, name="hero")
        pr = {"project_root": root}
        call("mode8_project_info", "mode8_project_info", **pr)
        call("mode8_project_get_asset", "mode8_project_get_asset", **pr, asset="hero")
        call("mode8_project_create_asset", "mode8_project_create_asset", **pr, name="knight", archetype="knight_right")
        info = mcp_server.call_tool_sync("mode8_project_get_asset", {**pr, "asset": "hero"})[0]
        master = str(Path(root) / "assets" / "hero" / "master.png")
        call("mode8_project_save_master", "mode8_project_save_master", **pr, asset="hero", image_path=master,
             expected_sha256=info["master_sha256"])
        frame = info["frames"][0]
        call("mode8_project_save_override", "mode8_project_save_override", **pr, asset="hero", frame=frame,
             image_path=str(Path(root) / "assets" / "hero" / "frames" / f"{frame}.png"))
        call("mode8_project_history", "mode8_project_history", **pr, asset="hero")
        call("mode8_project_undo", "mode8_project_undo", **pr, asset="hero")
        call("mode8_project_redo", "mode8_project_redo", **pr, asset="hero")
        call("mode8_project_layers (flat)", "mode8_project_layers", **pr, asset="hero")
        call("mode8_project_save_layer", "mode8_project_save_layer", **pr, asset="hero", image_path=master)
        call("mode8_project_layers", "mode8_project_layers", **pr, asset="hero")
        call("mode8_project_edit_layers", "mode8_project_edit_layers", **pr, asset="hero", action="merge_down",
             layer_id="layer-1")
        for uri in mcp_server.RESOURCES:
            self.docs["mcp"][f"resource {uri}"] = json.loads(mcp_server.read_resource_json(uri))

    # ------------------------------------------------------------------ studio
    def studio(self) -> None:
        from mode8.project import init_project

        root = self.tmp / "studio"
        init_project(root, name="golden")
        app = create_app(root, allowed_hosts=["testserver"], token=TOKEN, enable_watcher=False)
        client = TestClient(app, raise_server_exceptions=False)
        self.studio_seen: set[tuple[str, str]] = set()

        def req(method: str, route: str, path: str | None = None, body=None, status: int | None = None) -> dict:
            path = path or route
            r = client.request(method, path, headers=H, **({} if body is None else {"json": body}))
            assert r.status_code < 400 and (status is None or r.status_code == status), (method, path, r.text[:400])
            self.studio_seen.add((method, route))
            ctype = r.headers.get("content-type", "")
            doc = r.json() if "json" in ctype else {"content_type": ctype.split(";")[0]}
            self.docs["studio"][f"{method} {route}"] = doc
            return doc

        A = "/api/assets/{name}"
        try:
            req("GET", "/api/info")
            req("GET", "/api/doctor")
            req("GET", "/api/palettes")
            req("POST", "/api/palettes/import", body={"name": "mine", "text": "#ff0000\n#00ff00\n"}, status=201)
            req("PUT", "/api/palettes/{name}", "/api/palettes/mine", body={"colors": ["#ff0000", "#0000ff"]})
            req("POST", "/api/assets", body={"name": "hero", "archetype": "knight_right"}, status=201)
            import base64
            imp_buf = io.BytesIO()
            Image.new("RGBA", (8, 8), (200, 40, 40, 255)).save(imp_buf, "PNG")
            req("POST", "/api/assets/import", body={
                "filename": "dropped.png",
                "data_b64": base64.b64encode(imp_buf.getvalue()).decode("ascii"),
            }, status=201)
            req("POST", "/api/project/starter", body={"template": "topdown"})
            req("GET", "/api/assets")
            p = lambda rest="": "/api/assets/hero" + rest  # noqa: E731
            req("GET", A, p())
            px = req("GET", A + "/pixels/{kind}", p("/pixels/master"))
            req("PUT", A + "/pixels/{kind}", p("/pixels/master"),
                body={k: px[k] for k in ("width", "height", "rgba_b64")})
            req("GET", A + "/image/{kind}", p("/image/master"))
            req("GET", A + "/lint", p("/lint"))
            req("POST", A + "/lint", p("/lint"), body={"quality": True})
            req("POST", A + "/lint-fix", p("/lint-fix"), body={})
            req("POST", A + "/draft", p("/draft"), body={"archetype": "knight_right"})
            req("POST", A + "/parts", p("/parts"), body={})
            req("POST", A + "/rig", p("/rig"), body={})
            req("POST", A + "/outline", p("/outline"), body={})
            req("POST", A + "/palette-swap", p("/palette-swap"), body={"palette": PALETTE})
            req("POST", A + "/undo", p("/undo"), body={})
            req("POST", A + "/redo", p("/redo"), body={})
            req("GET", A + "/history", p("/history"))
            req("POST", A + "/export", p("/export"), body={"formats": ["atlas", "godot", "gif", "pixi", "aseprite"]})
            req("GET", "/api/exports/{name}/{filename}", "/api/exports/hero/hero_atlas.png")
            req("POST", A + "/layers", p("/layers"), body={})
            req("GET", A + "/layers", p("/layers"))
            req("PATCH", A + "/layers/{layer_id}", p("/layers/base"), body={"name": "Base layer"})
            dup = req("POST", A + "/layers/{layer_id}/duplicate", p("/layers/base/duplicate"), body={})
            ids = [l["id"] for l in dup["layers"]]
            req("POST", A + "/layers/reorder", p("/layers/reorder"), body={"order": ids[::-1]})
            lp = req("GET", A + "/pixels/{kind}", p("/pixels/layer:base"))
            req("PUT", A + "/pixels/{kind}", p("/pixels/layer:base"),
                body={k: lp[k] for k in ("width", "height", "rgba_b64")})
            self.docs["studio"]["GET .../pixels/layer:<id>"] = lp
            req("POST", A + "/layers/{layer_id}/merge-down", p(f"/layers/{ids[0]}/merge-down"), body={})
            client.post(p("/layers"), headers=H, json={"layer_id": "gone"})
            req("DELETE", A + "/layers/{layer_id}", p("/layers/gone"), body={})
            req("POST", A + "/wrap-shift", p("/wrap-shift"), body={"dx": 1})
            req("POST", A + "/layers/flatten", p("/layers/flatten"), body={})
            # round 2 (ST-11..ST-13): exports on disk, boxes, frames, canvas, rename / duplicate / delete / restore
            req("GET", "/api/exports/{name}", "/api/exports/hero")
            req("GET", "/api/exports/{name}.zip", "/api/exports/hero.zip")
            req("GET", A + "/boxes", p("/boxes"))
            req("PUT", A + "/boxes", p("/boxes"), body={"body": "auto"})
            req("POST", A + "/frames", p("/frames"), body={"op": "timing", "animation": "idle", "fps": 6})
            req("POST", A + "/resize", p("/resize"), body={"width": 66, "height": 72, "anchor": "c"})
            req("POST", A + "/duplicate", p("/duplicate"), body={"new_name": "hero2"}, status=201)
            req("POST", A + "/rename", "/api/assets/hero2/rename", body={"new_name": "hero3"})
            gone = req("DELETE", A, "/api/assets/hero3", body={})
            req("POST", "/api/assets/restore", body={"token": gone["restore"]})
            req("GET", "/api/jobs")
            req("DELETE", "/api/palettes/{name}", "/api/palettes/mine", body={"force": True})
            req("GET", "/source")
            with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
                self.docs["studio"]["WEBSOCKET /ws hello"] = ws.receive_json()
                self.studio_seen.add(("WEBSOCKET", "/ws"))
        finally:
            app.state.studio.jobs.shutdown(wait=True)
            client.close()


@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
class TestOutputsGolden(_TmpCase):
    def test_outputs_match_the_golden(self) -> None:
        # Pin GODOT_BIN to a nonexistent binary so doctor's `environment.godot` shape is identical
        # on developer machines with Godot installed and on headless CI runners without it.
        with mock.patch.dict(os.environ, {"GODOT_BIN": "__mode8_no_godot_in_golden__"}):
            corpus = _Corpus(self.dir)
            corpus.cli()
            corpus.mcp()
            corpus.studio()
        tmp = str(self.dir)
        current = {surface: {label: _shape(doc, tmp) for label, doc in sorted(docs.items())}
                   for surface, docs in corpus.docs.items()}

        # coverage: every subcommand / tool / route is in the golden or skipped with a reason
        every_cli = set(_commands(cli._build_parser()))
        covered = {label.split(" (")[0] for label in corpus.docs["cli"]}
        covered = {c for c in every_cli if any(lab == c or lab.startswith(c + " ") for lab in covered)}
        self.assertEqual(every_cli - covered - set(NOT_RUN), set(), "CLI subcommands missing from the golden")
        self.assertEqual(set(mcp_server.TOOL_NAMES) - set(corpus.docs["mcp"]) - set(MCP_GOLDEN_SKIP), set())
        from mode8.schema import STUDIO_ROUTES

        self.assertEqual(set(STUDIO_ROUTES) - corpus.studio_seen - set(STUDIO_GOLDEN_SKIP), set(),
                         "Studio routes missing from the golden")

        # rule: `error` is reserved for the failure envelope -- no success document carries it
        for surface, docs in corpus.docs.items():
            for label, doc in docs.items():
                if label == "schema":
                    continue  # the schema documents the envelopes themselves
                with self.subTest(surface=surface, label=label):
                    self.assertEqual(_error_keys(doc), [], f"{surface} {label}: success document has an error key")
                    if isinstance(doc, dict) and "content_type" not in doc and not label.startswith("WEBSOCKET"):
                        self.assertIs(doc.get("ok"), True, f"{surface} {label}")

        if os.environ.get(REGEN_ENV):
            OUTPUTS_GOLDEN.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        self.assertTrue(OUTPUTS_GOLDEN.is_file(), f"missing {OUTPUTS_GOLDEN}; run with {REGEN_ENV}=1 to create it")
        golden = json.loads(OUTPUTS_GOLDEN.read_text(encoding="utf-8"))
        for surface in ("cli", "mcp", "studio"):
            for label in sorted(set(golden.get(surface, {})) | set(current[surface])):
                with self.subTest(surface=surface, label=label):
                    want = set(_flatten(golden.get(surface, {}).get(label, {})))
                    have = set(_flatten(current[surface].get(label, {})))
                    self.assertEqual(have, want, f"{surface} {label!r} output shape drifted:\n  removed: "
                                     f"{sorted(want - have)}\n  added: {sorted(have - want)}\n"
                                     f"(review, then regenerate: {REGEN_ENV}=1 python -m unittest "
                                     "tests.test_contract_v1.TestOutputsGolden)")
