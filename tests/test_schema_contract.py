"""The v1 machine-readable contract: `mode8 schema`, its golden snapshot, the CLI JSON-output contract,
usage errors and project-format version checks.

Regenerate the golden after a *reviewed* CLI / MCP / format / project / HTTP surface change with::

    MODE8_REGEN_GOLDEN=1 .venv/bin/python -m unittest tests.test_schema_contract
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import cli, schema
from mode8.engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS
from mode8.export import EXPORT_FORMATS
from mode8.project import (
    PROJECT_FORMAT_VERSION,
    SIDECAR_KEYS,
    SIDECAR_SCHEMA,
    Mode8Project,
    ProjectVersionError,
    _default_config,
    check_project_version,
    init_project,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN = Path(__file__).resolve().parent / "golden" / "schema_v1.json"
REGEN_ENV = "MODE8_REGEN_GOLDEN"
PAL = "nes_crimson_hero"

try:
    import starlette  # noqa: F401

    HAS_STARLETTE = True
except ImportError:  # pragma: no cover - core-only install
    HAS_STARLETTE = False

# Installed in a subprocess to simulate a core-only install (no optional extras importable).
_BLOCK_EXTRAS = """
import importlib.abc, sys
class _Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split('.')[0] in ('mcp', 'starlette', 'uvicorn', 'anyio', 'watchfiles', 'sse_starlette'):
            raise ImportError('blocked optional dependency: ' + name)
        return None
sys.meta_path.insert(0, _Block())
"""


def _golden_doc(doc: dict) -> dict:
    """The golden-tested part of the schema (everything but the release number)."""
    return {k: v for k, v in doc.items() if k != "mode8_version"}


def _diff_paths(a, b, path: str = "$", out: list[str] | None = None, limit: int = 25) -> list[str]:
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}.{k}: added")
            elif k not in b:
                out.append(f"{path}.{k}: removed")
            else:
                _diff_paths(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            _diff_paths(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(f"{path}: {json.dumps(a)[:80]} -> {json.dumps(b)[:80]}")
    return out


def _run(argv: list) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as exc:
            code = exc.code
    return int(code), out.getvalue(), err.getvalue()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestSchemaGolden(unittest.TestCase):
    def test_golden_snapshot(self) -> None:
        current = _golden_doc(schema.build_schema())
        if os.environ.get(REGEN_ENV):
            GOLDEN.parent.mkdir(parents=True, exist_ok=True)
            GOLDEN.write_text(json.dumps(current, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8")
        self.assertTrue(GOLDEN.is_file(), f"missing {GOLDEN}; run with {REGEN_ENV}=1 to create it")
        text = GOLDEN.read_text(encoding="utf-8")
        golden = json.loads(text)
        self.assertEqual(text, json.dumps(golden, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
                         f"{GOLDEN.name} is not canonical; regenerate it with {REGEN_ENV}=1")
        diffs = _diff_paths(golden, current)
        self.assertEqual(
            diffs, [],
            "the public CLI / MCP / format surface changed. If the change is intended, review it and "
            f"regenerate the golden: {REGEN_ENV}=1 python -m unittest tests.test_schema_contract\n"
            + "\n".join(diffs))


class TestSchemaDocument(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = schema.build_schema()

    def test_top_level_shape(self) -> None:
        self.assertEqual(self.doc["schema_version"], 1)
        self.assertEqual(self.doc["sections"], list(schema.SECTIONS))
        self.assertEqual(set(self.doc), {"schema_version", "mode8_version", "sections", *schema.SECTIONS})
        import mode8

        self.assertEqual(self.doc["mode8_version"], mode8.__version__)

    def test_deterministic(self) -> None:
        a = schema.dumps_schema(schema.build_schema())
        b = schema.dumps_schema(schema.build_schema())
        self.assertEqual(a, b)
        self.assertEqual(a, json.dumps(json.loads(a), sort_keys=True, ensure_ascii=False))

    def test_cli_section_matches_parser(self) -> None:
        sub = cli._build_parser()._subparsers._group_actions[0]
        commands = self.doc["cli"]["commands"]
        self.assertEqual(set(commands), set(sub.choices))
        self.assertEqual(self.doc["cli"]["command_count"], 30)  # 1.0's 26 + `list` + `icons` + `compose` + `skill`
        self.assertIn("list", commands)
        self.assertIn("compose", commands)
        self.assertEqual(set(commands["compose"]["subcommands"]), {"vn", "iso"})
        self.assertIn("schema", commands)
        self.assertEqual(set(commands["layers"]["subcommands"]),
                         {"list", "add", "set", "delete", "reorder", "merge-down", "flatten"})
        self.assertEqual(set(commands["aseprite"]["subcommands"]), {"export", "import"})
        for name, cmd in commands.items():
            with self.subTest(command=name):
                self.assertTrue(cmd["help"])
                for arg in cmd["arguments"]:
                    self.assertTrue({"name", "type", "default", "choices", "required", "help"} <= set(arg))
        export = {a["name"]: a for a in commands["export"]["arguments"]}
        # round 2 (T5-5): `mode8 export ASSET` inside a project has a default out-dir, so the flag is optional
        # in the parser and required by the command for plain frame inputs (an InputError, param out_dir)
        self.assertFalse(export["--out-dir"]["required"])
        self.assertTrue(commands["tile"]["arguments"] and {a["name"]: a for a in commands["ui"]["arguments"]}
                        ["--out-dir"]["required"])
        self.assertEqual(export["--pixels-per-unit"]["type"], "positive_int")
        self.assertEqual(export["inputs"]["nargs"], "+")
        self.assertEqual(export["--facing"]["choices"], ["left", "right"])
        section = {a["name"]: a for a in commands["schema"]["arguments"]}["--section"]
        self.assertEqual(section["choices"], list(schema.SECTIONS))
        self.assertIn(["--tile-x", "--no-tile-x"], commands["gen"]["mutually_exclusive"])
        # --json / --human are global switches (accepted anywhere): listed once, under global_flags
        top = {a["name"]: a for a in self.doc["cli"]["global_flags"]}
        self.assertEqual((top["--json"]["const"], top["--human"]["const"]), ("json", "human"))
        self.assertNotIn(["--json", "--human"], commands["gen"]["mutually_exclusive"])
        for name, cmd in commands.items():
            self.assertNotIn("--json", {a["name"] for a in cmd["arguments"]}, name)
        self.assertEqual(self.doc["cli"]["output"]["format"]["flags"], {"--json": "json", "--human": "human"})

    def test_mcp_section(self) -> None:
        from mode8.mcp_server import TOOL_NAMES

        mcp = self.doc["mcp"]
        self.assertTrue(mcp["available"])
        self.assertEqual(set(mcp["tools"]), set(TOOL_NAMES))
        self.assertEqual(mcp["tool_count"], len(TOOL_NAMES))
        for name, tool in mcp["tools"].items():
            with self.subTest(tool=name):
                self.assertEqual(tool["input_schema"]["type"], "object")
                self.assertTrue(tool["description"])
        self.assertEqual(set(mcp["resources"]), {"mode8://palettes", "mode8://archetypes"})

    def test_formats_section(self) -> None:
        fmts = self.doc["formats"]
        self.assertEqual(set(fmts["export"]), set(EXPORT_FORMATS))
        for fmt in ("atlas", "godot", "gif", "godot_scene", "normal", "emission"):
            self.assertEqual(fmts["export"][fmt]["stability"], "stable", fmt)
        for fmt in ENGINE_FORMATS:
            want = "experimental" if fmt in EXPERIMENTAL_ENGINE_FORMATS else "stable"
            self.assertEqual(fmts["export"][fmt], {"group": "engine", "stability": want})
        self.assertEqual(fmts["export"]["unity"]["stability"], "experimental")
        quality = fmts["quality"]
        self.assertEqual(quality["score"]["stability"], "experimental")
        self.assertEqual(quality["result_keys"]["score"], "experimental")
        self.assertEqual(set(quality["metrics"].values()), {"stable"})
        self.assertIn("orphan_pixels", quality["metrics"])

    def test_project_section(self) -> None:
        proj = self.doc["project"]
        self.assertEqual(proj["format_version"], PROJECT_FORMAT_VERSION)
        self.assertEqual(proj["sidecar"]["schema"], SIDECAR_SCHEMA)
        # round 2 (T1-8): `comfy_start` is an optional key (the opt-in ComfyUI restart command); init never writes it
        self.assertEqual(set(proj["config_keys"]), set(_default_config("x", "p", (1, 1), "u")) | {"comfy_start"})
        self.assertEqual(set(proj["sidecar"]["keys"]), set(SIDECAR_KEYS))

    def test_sidecar_core_keys_match_create_asset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            init_project(tmp)
            project = Mode8Project(tmp)
            project.create_asset("hero", size=(4, 4))
            sidecar = project._read_sidecar("hero")
        expected = {k for k, v in SIDECAR_KEYS.items() if v["kind"] in ("core", "bookkeeping")}
        self.assertEqual(set(sidecar), expected)
        self.assertEqual(sidecar["schema"], SIDECAR_SCHEMA)

    def test_section_filter(self) -> None:
        doc = schema.build_schema("exit_codes")
        self.assertEqual(set(doc), {"schema_version", "mode8_version", "sections", "exit_codes"})
        self.assertEqual(doc["exit_codes"]["USAGE"]["code"], 2)
        with self.assertRaises(ValueError):
            schema.build_schema("nope")

    @unittest.skipUnless(HAS_STARLETTE, "studio extra (starlette) not installed")
    def test_http_static_table_matches_studio_app(self) -> None:
        from starlette.routing import Mount, Route, WebSocketRoute

        from mode8.studio import app as studio_app

        with tempfile.TemporaryDirectory() as tmp:
            init_project(tmp)
            app = studio_app.create_app(tmp, require_token=False, enable_watcher=False)
            live: set[tuple[str, str]] = set()
            for r in app.routes:
                if isinstance(r, Route):
                    live |= {(m, r.path) for m in r.methods - {"HEAD"}}
                elif isinstance(r, WebSocketRoute):
                    live.add(("WEBSOCKET", r.path))
                elif isinstance(r, Mount):
                    live.add(("GET", r.path + "/{path}"))
            bodies: dict[str, tuple[str, ...]] = {}
            for r in app.routes:
                if isinstance(r, Route):
                    fields = getattr(r.endpoint, "body_fields", None)
                    for m in r.methods & {"POST", "PUT", "PATCH", "DELETE"}:
                        if fields is not None:
                            bodies[f"{m} {r.path}"] = tuple(sorted(fields))
            app.state.studio.jobs.shutdown(wait=False)
        self.assertEqual({k: tuple(sorted(v)) for k, v in schema.STUDIO_BODY_FIELDS.items()}, bodies,
                         "update mode8.schema.STUDIO_BODY_FIELDS (and the golden) to match the Studio routes")
        self.assertEqual({k: tuple(sorted(v)) for k, v in schema.STUDIO_PIXEL_BODY_FIELDS.items()},
                         {k: tuple(sorted(v)) for k, v in studio_app._PIXEL_FIELDS.items()})
        self.assertEqual(set(schema.STUDIO_ROUTES), live,
                         "update mode8.schema.STUDIO_ROUTES (and the golden) to match the Studio routes")
        self.assertEqual(len(schema.STUDIO_ROUTES), len(set(schema.STUDIO_ROUTES)))
        self.assertEqual(schema.STUDIO_DEFAULT_HOST, studio_app.DEFAULT_HOST)
        self.assertEqual(schema.STUDIO_DEFAULT_PORT, studio_app.DEFAULT_PORT)
        self.assertEqual(schema.STUDIO_TOKEN_HEADER.lower(), studio_app.TOKEN_HEADER)
        self.assertEqual(schema.STUDIO_TOKEN_COOKIE, studio_app.TOKEN_COOKIE)
        self.assertEqual(schema.STUDIO_MAX_BODY_BYTES, studio_app.MAX_BODY_BYTES)
        self.assertEqual(schema.STUDIO_MAX_IMAGE_BODY_BYTES, studio_app.MAX_IMAGE_BODY_BYTES)

    def test_core_only_install_prints_the_same_schema(self) -> None:
        code = _BLOCK_EXTRAS + (
            "import contextlib, io, json\n"
            "from mode8 import cli, mcp_server\n"
            "buf = io.StringIO()\n"
            "with contextlib.redirect_stdout(buf):\n"
            "    rc = cli.main(['schema'])\n"
            "loaded = sorted(m for m in sys.modules if m.split('.')[0] in ('mcp', 'starlette', 'uvicorn'))\n"
            "print(json.dumps({'rc': rc, 'has_mcp': mcp_server.HAS_MCP, 'loaded': loaded, 'out': buf.getvalue()}))\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True,
                              timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(res["rc"], 0)
        self.assertFalse(res["has_mcp"])
        self.assertEqual(res["loaded"], [])
        self.assertEqual(json.loads(res["out"]), {"ok": True, **self.doc})  # the CLI envelope adds "ok": true


class TestCliJsonContract(unittest.TestCase):
    """Every offline subcommand prints exactly one JSON object on stdout (servers `mcp` / `studio` excluded)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.covered: set[str] = set()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def one_json(self, *argv, codes=(0, 1)) -> dict:
        code, out, _err = _run(list(argv))
        self.covered.add(str(argv[0]))
        self.assertIn(code, codes, f"{argv}: {out}")
        doc = json.loads(out)  # raises on zero or several JSON documents
        self.assertIsInstance(doc, dict)
        self.assertEqual(out.strip().count("\n"), 0, f"{argv[0]} printed more than one line")
        if code in (2, 3):
            self.assertIs(doc["ok"], False)
            self.assertTrue({"type", "msg"} <= set(doc["error"]))
        else:
            self.assertIs(doc["ok"], True, f"{argv}: {out}")  # every success document carries ok: true
        return doc

    def test_every_offline_subcommand(self) -> None:
        d = self.dir
        self.one_json("schema", "--section", "exit_codes", codes=(0,))
        self.one_json("init", d / "proj0", codes=(0,))
        self.one_json("draft", "knight_right", "--out", d / "draft.png", "--palette", PAL, codes=(0,))
        # kleinedit without --draft: InputError before ComfyUI (no palette is fine since BC4: an auto palette)
        self.one_json("gen", "a knight", "--out", d / "gen.png", codes=(2,))
        # icons: more than 16 items is an InputError before ComfyUI is contacted
        self.one_json("icons", *[f"item {i}" for i in range(17)], "--out-dir", d / "icons", codes=(2,))
        self.one_json("list", "palettes", codes=(0,))
        Image.new("RGBA", (32, 36), (0, 0, 0, 0)).save(d / "empty_mask.png")
        self.one_json("inpaint", d / "draft.png", "x", "--mask", d / "empty_mask.png", "--palette", PAL,
                      "--out", d / "inp.png", codes=(2,))  # empty mask: InputError before ComfyUI
        (d / "cast.json").write_text(json.dumps({"palette": PAL, "n": 1, "members": [
            {"name": "hero", "archetype": "knight_right", "prompt": "knight"}]}))
        with mock.patch.dict(os.environ, {"COMFY_URL": f"http://127.0.0.1:{_free_port()}"}):
            self.one_json("cast", d / "cast.json", "--out-dir", d / "cast", "--dry-run", codes=(0,))
        self.one_json("parts", d / "draft.png", "--out", d / "parts.png", codes=(0,))
        self.one_json("anim", d / "draft.png", "--rig", "humanoid", "--out-dir", d / "frames",
                      "--frames", "idle,walk", codes=(0,))
        self.one_json("tile", "brick", "--out", d / "brick.png", "--palette", PAL, codes=(0,))
        self.one_json("autotile", "brick", "--out-dir", d / "auto", "--palette", PAL)
        self.one_json("aseprite", "export", d / "frames", "--out", d / "a.aseprite", codes=(0,))
        self.one_json("aseprite", "import", d / "a.aseprite", "--out-dir", d / "ase", codes=(0,))
        self.one_json("lint", d / "draft.png", "--palette", PAL, "--quality")
        self.one_json("pixelize", d / "brick.png", "--out", d / "px.png", "--size", "8x8", "--colors", "4",
                      codes=(0,))
        self.one_json("export", d / "frames", "--out-dir", d / "export", "--formats", "atlas,godot", codes=(0,))
        self.one_json("ui", "--kinds", "panel", "--out-dir", d / "ui", "--palette", PAL)
        self.one_json("font", "--out-dir", d / "font", codes=(0,))
        self.one_json("import", d / "frames", "--project-root", d / "proj", "--name", "hero", codes=(0,))
        self.one_json("maps", d / "frames", "--out-dir", d / "maps", codes=(0,))
        self.one_json("recolor", d / "brick.png", "--out-dir", d / "recolor", "--target-palette", "nes_bone_knight", codes=(0,))
        self.one_json("fx", "--kinds", "sparkle", "--out-dir", d / "fx", "--frame-count", "2", codes=(0,))
        self.one_json("compose", "vn", d / "brick.png", "--text", "Hi.", "--palette", "pc98_16",
                      "--out", d / "cvn.png")
        self.one_json("doctor", "--comfy-url", f"http://127.0.0.1:{_free_port()}", codes=(1,))
        self.one_json("setup", "--comfy-dir", d / "comfy", "--dry-run")
        self.one_json("skill", codes=(0,))
        self.one_json("verify", "--assets-dir", d / "frames")
        self.one_json("layers", "list", "--project-root", d / "proj", "--asset", "hero", codes=(0,))
        commands = set(cli._build_parser()._subparsers._group_actions[0].choices)
        self.assertEqual(self.covered, commands - {"mcp", "studio"})


class TestUsageErrors(unittest.TestCase):
    def usage_error(self, *argv) -> dict:
        code, out, err = _run(list(argv))
        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertEqual(set(doc), {"ok", "error"})
        self.assertIs(doc["ok"], False)
        self.assertEqual(set(doc["error"]), {"type", "msg", "usage"})
        self.assertEqual(doc["error"]["type"], "UsageError")
        self.assertTrue(doc["error"]["usage"].startswith("usage: mode8"))
        self.assertNotIn("\x1b[", out)
        self.assertIn("error:", err)  # the human message stays on stderr
        self.assertIn(doc["error"]["msg"], err)
        return doc["error"]

    def test_usage_error_shapes(self) -> None:
        self.assertIn("required", self.usage_error()["msg"])
        err = self.usage_error("export")
        # round 2 (T5-5): --out-dir is optional (a project asset has a default); the inputs are still required
        self.assertIn("INPUT", err["msg"])
        self.assertTrue(err["usage"].startswith("usage: mode8 export"))
        self.assertIn("invalid choice", self.usage_error("schema", "--section", "nope")["msg"])
        self.assertIn("invalid choice", self.usage_error("frobnicate")["msg"])
        err = self.usage_error("layers", "set", "--project-root", ".", "--asset", "a", "--layer", "b", "--visible",
                               "--hidden")
        self.assertIn("not allowed with", err["msg"])
        self.assertIn("--size", self.usage_error("tile", "brick", "--out", "x.png", "--size", "0x4")["msg"])
        self.assertIn("unrecognized", self.usage_error("font", "--out-dir", "x", "--bogus")["msg"])

    def test_still_raises_system_exit_2(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["export"])
        self.assertEqual(ctx.exception.code, 2)


class TestProjectVersion(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root)
        Mode8Project(self.root).create_asset("hero", size=(4, 4))
        cfg = (self.root / "mode8.toml").read_text(encoding="utf-8")
        self.assertIn(f"version = {PROJECT_FORMAT_VERSION}\n", cfg)
        newer = PROJECT_FORMAT_VERSION + 1
        self.newer = newer
        (self.root / "mode8.toml").write_text(cfg.replace(f"version = {PROJECT_FORMAT_VERSION}\n",
                                                          f"version = {newer}\n"), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_load_config_refuses_newer_version(self) -> None:
        with self.assertRaises(ProjectVersionError) as ctx:
            Mode8Project(self.root).load_config()
        exc = ctx.exception
        self.assertIsInstance(exc, ValueError)
        self.assertEqual((exc.project_version, exc.supported_version), (self.newer, PROJECT_FORMAT_VERSION))
        self.assertTrue(exc.path.endswith("mode8.toml"))
        self.assertIn("newer", str(exc))
        with self.assertRaises(ProjectVersionError):
            init_project(self.root)  # an existing config is loaded, never overwritten

    def test_version_validation(self) -> None:
        self.assertEqual(check_project_version({}), PROJECT_FORMAT_VERSION)
        self.assertEqual(check_project_version({"version": PROJECT_FORMAT_VERSION}), PROJECT_FORMAT_VERSION)
        for bad in ("1", 0, -1, True, 1.5, PROJECT_FORMAT_VERSION + 1):
            with self.subTest(version=bad), self.assertRaises(ProjectVersionError):
                check_project_version({"version": bad})

    def test_cli_structured_error(self) -> None:
        code, out, _ = _run(["layers", "list", "--project-root", self.root, "--asset", "hero"])
        self.assertEqual(code, 3)
        err = json.loads(out)["error"]
        self.assertEqual(err["type"], "ProjectVersionError")
        self.assertEqual((err["project_version"], err["supported_version"]), (self.newer, PROJECT_FORMAT_VERSION))
        self.assertTrue(err["path"].endswith("mode8.toml"))
        code, out, _ = _run(["init", self.root])
        self.assertEqual((code, json.loads(out)["error"]["type"]), (3, "ProjectVersionError"))

    def test_mcp_structured_error(self) -> None:
        from mode8.mcp_server import call_tool_sync

        report, previews, is_error = call_tool_sync("mode8_project_info", {"project_root": str(self.root)})
        self.assertTrue(is_error)
        self.assertEqual(previews, [])
        self.assertIs(report["ok"], False)
        self.assertEqual(report["error"]["type"], "ProjectVersionError")
        self.assertIn("newer", report["error"]["msg"])

    @unittest.skipUnless(HAS_STARLETTE, "studio extra (starlette) not installed")
    def test_studio_refuses_to_open(self) -> None:
        from mode8.studio import create_app

        with self.assertRaises(ProjectVersionError):
            create_app(self.root, require_token=False, enable_watcher=False)
        with mock.patch("uvicorn.run", side_effect=AssertionError("server must not start")), \
                mock.patch("webbrowser.open"):
            code, out, _ = _run(["studio", self.root, "--no-browser"])
        self.assertEqual(code, 3)
        err = json.loads(out)["error"]
        self.assertEqual(err["type"], "ProjectVersionError")
        self.assertEqual(err["supported_version"], PROJECT_FORMAT_VERSION)


if __name__ == "__main__":
    unittest.main()
