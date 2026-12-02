"""Regression tests for the post-1.0 fix track F3 (surfaces & contract).

AssetExistsError on every surface, schema error extras, `layers list` refusing editing flags, the rendered
Mode8Project signature, subcommand usage on unrecognized arguments, Studio export `formats` as a comma string,
ComfyUI URL precedence (--comfy-url > COMFY_URL > mode8.toml > default), `mode8_recolor` shader params,
install hints, `draft` help, the README screenshot, MANIFEST.in and the CHANGELOG.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pickle
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import mode8
from mode8 import cli, gen, mcp_server
from mode8.contract import render_markdown
from mode8.errors import AssetExistsError, InputError, error_payload
from mode8.project import Mode8Project, init_project
from mode8.schema import build_schema

try:
    from starlette.testclient import TestClient

    from mode8.studio import create_app

    HAS_STUDIO = True
except ImportError:  # pragma: no cover - optional extra
    HAS_STUDIO = False

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "f3-token-0123456789abcdef"
H = {"X-Mode8-Token": TOKEN}


def run_cli(*argv: str) -> tuple[int, dict, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as exc:  # argparse usage errors
            code = int(exc.code or 0)
    text = out.getvalue().strip()
    return code, (json.loads(text.splitlines()[-1]) if text else {}), err.getvalue()


def _sprite(path: Path, size=(8, 8)) -> str:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(1, size[0] - 1):
        for y in range(1, size[1] - 1):
            im.putpixel((x, y), (200, 32, 16, 255) if y < size[1] // 2 else (68, 12, 24, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return str(path)


@contextlib.contextmanager
def _cwd(path: Path):
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


# ------------------------------------------------------------------------------------------ 1. AssetExistsError

class AssetExistsErrorTest(TmpCase):
    def test_class_and_exports(self) -> None:
        self.assertIs(mode8.AssetExistsError, AssetExistsError)
        self.assertIn("AssetExistsError", mode8.__all__)
        self.assertIn("AssetExistsError", __import__("mode8.errors").errors.__all__)
        self.assertTrue(issubclass(AssetExistsError, InputError))
        self.assertTrue(issubclass(AssetExistsError, FileExistsError))  # pre-1.0.1 handlers keep working
        exc = pickle.loads(pickle.dumps(AssetExistsError("taken", asset="hero", path="assets/hero")))
        self.assertIsInstance(exc, AssetExistsError)
        self.assertEqual(exc.extra, {"asset": "hero", "path": "assets/hero"})

    def test_project_create_asset_raises_it(self) -> None:
        init_project(self.dir / "p")
        project = Mode8Project(self.dir / "p")
        project.create_asset("hero", size=(4, 4))
        with self.assertRaises(AssetExistsError) as cm:
            project.create_asset("hero", size=(4, 4))
        err = error_payload(cm.exception)["error"]
        self.assertEqual((err["type"], err["asset"], err["path"]), ("AssetExistsError", "hero", "assets/hero"))

    def test_cli_exit_code_2(self) -> None:
        with mock.patch.object(cli, "_dispatch", side_effect=AssetExistsError("asset already exists: x", asset="x",
                                                                                path="assets/x")):
            code, res, _ = run_cli("schema")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["type"], "AssetExistsError")
        self.assertEqual(res["error"]["asset"], "x")

    def test_mcp_type(self) -> None:
        root = self.dir / "p"
        init_project(root)
        rep, _, is_err = mcp_server.call_tool_sync("mode8_project_create_asset", {"project_root": str(root),
                                                                                  "name": "hero"})
        self.assertFalse(is_err, rep)
        rep, _, is_err = mcp_server.call_tool_sync("mode8_project_create_asset", {"project_root": str(root),
                                                                                  "name": "hero"})
        self.assertTrue(is_err)
        self.assertEqual(rep["error"]["type"], "AssetExistsError")
        self.assertEqual((rep["error"]["asset"], rep["error"]["path"]), ("hero", "assets/hero"))

    @unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
    def test_studio_409(self) -> None:
        root = self.dir / "p"
        init_project(root)
        app = create_app(root, allowed_hosts=["testserver"], token=TOKEN, enable_watcher=False)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                self.assertEqual(client.post("/api/assets", headers=H, json={"name": "hero"}).status_code, 201)
                r = client.post("/api/assets", headers=H, json={"name": "hero"})
                self.assertEqual(r.status_code, 409, r.text)
                self.assertEqual(r.json()["error"]["type"], "AssetExistsError")
                self.assertEqual(r.json()["error"]["asset"], "hero")
        finally:
            app.state.studio.jobs.shutdown(wait=True)

    def test_schema_and_contract_list_it(self) -> None:
        doc = build_schema()
        for section in (doc["cli"]["output"], doc["http"]["errors"]):
            self.assertIn("AssetExistsError", section["error_extra"])
        self.assertIn("AssetExistsError", doc["http"]["errors"]["studio_error_types"])
        self.assertIn("AssetExistsError", doc["http"]["errors"]["status"]["409"])
        text = render_markdown(doc)
        self.assertIn("| `AssetExistsError` | 2 | 409 |", text)


# --------------------------------------------------------------------------------------- 2. schema error extras

class ErrorExtrasTest(unittest.TestCase):
    def test_hint_and_fields_documented(self) -> None:
        extras = build_schema()["cli"]["output"]["error_extra"]
        self.assertTrue(any(x.startswith("hint") for x in extras["LayeredAssetError"]), extras["LayeredAssetError"])
        self.assertTrue(any(x.startswith("fields") for x in extras["InputError"]), extras["InputError"])


# --------------------------------------------------------------------------------------- 3. layers list flags

class LayersListFlagsTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.dir / "p"
        init_project(self.root)
        Mode8Project(self.root).create_asset("hero", size=(4, 4))

    def test_list_refuses_editing_flags(self) -> None:
        base = ("layers", "list", "--project-root", self.root, "--asset", "hero")
        code, res, _ = run_cli(*base)
        self.assertEqual(code, 0, res)
        code, res, _ = run_cli(*base, "--expected-sha256", res["master_sha256"])
        self.assertEqual(code, 2, res)
        self.assertEqual((res["error"]["type"], res["error"]["param"]), ("InputError", "expected_sha256"))
        self.assertIn("--expected-sha256", res["error"]["msg"])
        for actor in ("cli", "agent"):  # even the default value, given explicitly
            code, res, _ = run_cli(*base, "--actor", actor)
            self.assertEqual(code, 2, res)
            self.assertEqual(res["error"]["param"], "actor")
            self.assertIn("--actor", res["error"]["msg"])

    def test_edit_commands_keep_the_flags(self) -> None:
        code, res, _ = run_cli("layers", "add", "--project-root", self.root, "--asset", "hero")
        self.assertEqual(code, 0, res)
        code, res, _ = run_cli("layers", "add", "--project-root", self.root, "--asset", "hero", "--actor", "agent")
        self.assertEqual(code, 0, res)
        code, res, _ = run_cli("layers", "list", "--project-root", self.root, "--asset", "hero")
        self.assertEqual((code, res["layer_count"]), (0, 3), res)

    def test_schema_default_unchanged(self) -> None:
        args = build_schema()["cli"]["commands"]["layers"]["subcommands"]["list"]["arguments"]
        actor = next(a for a in args if a["name"] == "--actor")
        self.assertEqual(actor["default"], "cli")
        self.assertIs(type(json.loads(json.dumps(actor["default"]))), str)


# ---------------------------------------------------------------------------------- 4. Mode8Project signature

class ContractSignatureTest(unittest.TestCase):
    def test_real_constructor_signature(self) -> None:
        text = render_markdown()
        self.assertIn("`Mode8Project(root)` public methods:", text)
        self.assertNotIn("Mode8Project(project_root)", text)


# ----------------------------------------------------------------------------------- 5. subcommand usage

class SubcommandUsageTest(unittest.TestCase):
    def test_unrecognized_argument_shows_subcommand_usage(self) -> None:
        cases = {("lint", "x.png", "--bogus"): "usage: mode8 lint ",
                 ("layers", "list", "--project-root", ".", "--asset", "a", "--bogus"): "usage: mode8 layers list ",
                 ("aseprite", "export", "a.png", "--out", "a.aseprite", "--bogus", "1"): "usage: mode8 aseprite export "}
        for argv, usage in cases.items():
            with self.subTest(argv=argv):
                code, res, err = run_cli(*argv)
                self.assertEqual(code, 2)
                self.assertEqual(res["error"]["type"], "UsageError")
                self.assertIn("unrecognized arguments: --bogus", res["error"]["msg"])
                self.assertTrue(res["error"]["usage"].startswith(usage), res["error"]["usage"])
                self.assertIn(usage.strip(), err)

    def test_top_level_errors_keep_top_level_usage(self) -> None:
        code, res, _ = run_cli("no-such-command")
        self.assertEqual(code, 2)
        self.assertTrue(res["error"]["usage"].startswith("usage: mode8 [-h]"), res["error"]["usage"])


# ------------------------------------------------------------------------------- 6. Studio export formats

@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
class StudioExportFormatsTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        root = self.dir / "p"
        init_project(root)
        self.app = create_app(root, allowed_hosts=["testserver"], token=TOKEN, enable_watcher=False)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.assertEqual(self.client.post("/api/assets", headers=H, json={"name": "hero", "archetype": "slime"})
                         .status_code, 201)

    def tearDown(self) -> None:
        self.app.state.studio.jobs.shutdown(wait=True)
        self.client.close()
        super().tearDown()

    def test_comma_string(self) -> None:
        r = self.client.post("/api/assets/hero/export", headers=H, json={"formats": "atlas, gif"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["formats"], ["atlas", "gif"])
        r = self.client.post("/api/assets/hero/export", headers=H, json={"formats": ["atlas"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["formats"], ["atlas"])

    def test_errors_name_the_param(self) -> None:
        for formats in ("", "atlas,bogus", 3, ["atlas", 1]):
            with self.subTest(formats=formats):
                r = self.client.post("/api/assets/hero/export", headers=H, json={"formats": formats})
                self.assertEqual(r.status_code, 400, r.text)
                self.assertEqual(r.json()["error"]["param"], "formats")


# ------------------------------------------------------------------------------------- 7. ComfyUI URL

class ComfyUrlTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        os.environ.pop("COMFY_URL", None)

    def tearDown(self) -> None:
        self.env.stop()
        super().tearDown()

    def _project(self, url: str) -> Path:
        root = self.dir / "proj"
        init_project(root, comfy_url=url)
        (root / "sub").mkdir()
        return root

    def test_precedence(self) -> None:
        root = self._project("http://127.0.0.1:7001/")
        with _cwd(self.dir):
            self.assertEqual(gen.resolve_comfy_url(), gen.DEFAULT_COMFY_URL)
        with _cwd(root / "sub"):
            self.assertEqual(gen.resolve_comfy_url(), "http://127.0.0.1:7001")  # nearest mode8.toml upward
            os.environ["COMFY_URL"] = "http://127.0.0.1:7002"
            self.assertEqual(gen.resolve_comfy_url(), "http://127.0.0.1:7002")  # env beats mode8.toml
            self.assertEqual(gen.resolve_comfy_url("http://127.0.0.1:7003/"), "http://127.0.0.1:7003")  # flag wins
        self.assertEqual(gen.resolve_comfy_url(project_root=root), "http://127.0.0.1:7002")
        del os.environ["COMFY_URL"]
        self.assertEqual(gen.resolve_comfy_url(project_root=root), "http://127.0.0.1:7001")
        with gen.use_comfy_url("http://127.0.0.1:7004"):
            self.assertEqual(gen._comfy_url(), "http://127.0.0.1:7004")
            self.assertEqual(gen.resolve_comfy_url(), "http://127.0.0.1:7004")
        self.assertNotEqual(gen._comfy_url(), "http://127.0.0.1:7004")

    def test_invalid_url_is_input_error(self) -> None:
        for bad in ("localhost:8188", "ftp://x", "", 5):
            with self.subTest(bad=bad), self.assertRaises(InputError) as cm:
                gen.resolve_comfy_url(bad)
            self.assertEqual(cm.exception.extra.get("param"), "comfy_url")

    def _gen(self, *extra: str) -> tuple[int, dict]:
        code, res, _ = run_cli("gen", "a castle", "--out", self.dir / "o.png", "--palette", "nes_crimson_hero",
                               "--preset", "style", "--size", "16x16", "--n", "1", *extra)
        return code, res

    def test_cli_gen_uses_flag_then_project(self) -> None:
        code, res = self._gen("--comfy-url", "http://127.0.0.1:9")
        self.assertEqual(code, 3, res)
        self.assertIn("http://127.0.0.1:9", res["error"]["msg"])
        root = self._project("http://127.0.0.1:1/")
        with _cwd(root / "sub"):
            code, res = self._gen()
        self.assertEqual(code, 3, res)
        self.assertIn("ComfyUI not reachable at http://127.0.0.1:1 ", res["error"]["msg"])
        code, res = self._gen("--comfy-url", "not-a-url")
        self.assertEqual(code, 2, res)
        self.assertEqual(res["error"]["param"], "comfy_url")

    def test_inpaint_and_cast_take_the_flag(self) -> None:
        sprite = _sprite(self.dir / "m.png")
        code, res, _ = run_cli("inpaint", sprite, "fix", "--mask", sprite, "--palette", "nes_crimson_hero",
                               "--out", self.dir / "i.png", "--n", "1", "--comfy-url", "http://127.0.0.1:9")
        self.assertEqual(code, 3, res)
        self.assertIn("http://127.0.0.1:9", res["error"]["msg"])
        manifest = self.dir / "cast.json"
        manifest.write_text(json.dumps({"palette": "nes_crimson_hero", "members": [
            {"name": "a", "archetype": "slime", "prompt": "a slime"}]}), encoding="utf-8")
        code, res, _ = run_cli("cast", manifest, "--out-dir", self.dir / "cast", "--dry-run", "--comfy-url", "x")
        self.assertEqual(code, 2, res)
        self.assertEqual(res["error"]["param"], "comfy_url")
        code, res, _ = run_cli("cast", manifest, "--out-dir", self.dir / "cast", "--dry-run",
                               "--comfy-url", "http://127.0.0.1:9")
        self.assertEqual(code, 0, res)

    def test_doctor_reads_project(self) -> None:
        root = self._project("http://127.0.0.1:1")
        with _cwd(root):
            code, res, _ = run_cli("doctor")
        self.assertEqual(code, 1, res)
        self.assertEqual(res["comfy_url"], "http://127.0.0.1:1")

    def test_mcp_gen_param(self) -> None:
        spec = mcp_server._tool_specs()["mode8_gen"]["schema"]
        self.assertIn("comfy_url", spec["properties"])
        rep, _, is_err = mcp_server.call_tool_sync("mode8_gen", {
            "prompt": "a castle", "out": str(self.dir / "o.png"), "palette": "nes_crimson_hero", "preset": "style",
            "size": "16x16", "n": 1, "comfy_url": "http://127.0.0.1:9"})
        self.assertTrue(is_err)
        self.assertIn("http://127.0.0.1:9", rep["error"]["msg"])

    def test_cli_and_python_api_names(self) -> None:
        for cmd in ("gen", "inpaint", "cast"):
            args = build_schema()["cli"]["commands"][cmd]["arguments"]
            self.assertIn("--comfy-url", [a["name"] for a in args], cmd)
        import inspect

        from mode8.inpaint import generate_cast, inpaint_region
        for fn in (gen.generate_asset, inpaint_region, generate_cast):
            self.assertIn("comfy_url", inspect.signature(fn).parameters, fn.__name__)


# ------------------------------------------------------------------------------- 8. mode8_recolor shader

class McpRecolorShaderTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.src = _sprite(self.dir / "in" / "hero.png")

    def _call(self, **args) -> tuple[dict, bool]:
        rep, _, is_err = mcp_server.call_tool_sync("mode8_recolor", {"inputs": self.src, **args})
        return rep, is_err

    def test_shader_with_target_palette(self) -> None:
        out = self.dir / "a"
        rep, is_err = self._call(out_dir=str(out), target_palette="nes_ember_beast", shader=True)
        self.assertFalse(is_err, rep)
        self.assertTrue((out / "sprite_palette_swap.gdshader").is_file())
        self.assertTrue((out / "sprite_palettes.png").is_file())
        # BC13: Godot paths are relative to the .tres by default (godot_res_prefix forces res://...)
        tres = (out / "sprite_palette_swap.tres").read_text(encoding="utf-8")
        self.assertIn('path="sprite_palette_swap.gdshader"', tres)
        self.assertIn('path="sprite_palettes.png"', tres)
        self.assertNotIn("res://", tres)
        self.assertEqual(rep["shader"]["variants"], ["nes_ember_beast"])
        self.assertTrue(rep["files"])  # the recolor itself still ran

    def test_shader_only_with_variants(self) -> None:
        for variants in ("fire=nes_ember_beast,ice=nes_crimson_hero",
                         {"fire": "nes_ember_beast", "ice": "nes_crimson_hero"}):
            with self.subTest(variants=variants):
                out = self.dir / ("b" + str(type(variants).__name__))
                rep, is_err = self._call(out_dir=str(out), shader=True, variants=variants, name="boss",
                                         godot_res_prefix="res://art")
                self.assertFalse(is_err, rep)
                self.assertEqual(rep["shader"]["variants"], ["fire", "ice"])
                self.assertIn("res://art/boss_palettes.png",
                              (out / "boss_palette_swap.tres").read_text(encoding="utf-8"))
                self.assertNotIn("files", rep)  # shader only: no recolored PNGs

    def test_errors(self) -> None:
        rep, is_err = self._call(out_dir=str(self.dir / "c"))
        self.assertTrue(is_err)
        self.assertEqual(rep["error"]["type"], "InputError")
        rep, is_err = self._call(out_dir=str(self.dir / "c"), shader=True)
        self.assertTrue(is_err)
        self.assertEqual(rep["error"]["param"], "variants")
        rep, is_err = self._call(out_dir=str(self.dir / "c"), target_palette="nes_ember_beast", variants="a=b")
        self.assertTrue(is_err)
        self.assertEqual(rep["error"]["param"], "variants")
        rep, is_err = self._call(out_dir=str(self.dir / "c"), shader=True, variants="oops")
        self.assertTrue(is_err)
        self.assertEqual(rep["error"]["param"], "variants")

    def test_schema(self) -> None:
        props = mcp_server._tool_specs()["mode8_recolor"]["schema"]["properties"]
        self.assertEqual(props["shader"]["default"], False)
        self.assertIsNone(props["godot_res_prefix"]["default"])  # BC13: unset = paths relative to the .tres
        self.assertIn("variants", props)


# --------------------------------------------------------------------------- 9-13. hints, docs, packaging

class DocsAndHintsTest(unittest.TestCase):
    def test_install_hints_mention_source_checkout(self) -> None:
        self.assertIn('pip install -e ".[mcp]"', mcp_server.INSTALL_HINT)
        self.assertIn('pip install "mode8[mcp]"', mcp_server.INSTALL_HINT)
        if HAS_STUDIO:
            from mode8.studio import app as studio_app

            self.assertIn('pip install -e ".[studio]"', studio_app.INSTALL_HINT)
            self.assertIn('pip install "mode8[studio]"', studio_app.INSTALL_HINT)

    def test_draft_help(self) -> None:
        help_text = build_schema()["cli"]["commands"]["draft"]["help"]
        self.assertIn("top-down", help_text)
        self.assertIn("isometric", help_text)
        self.assertIn("top-down", mcp_server._tool_specs()["mode8_draft"]["description"])

    def test_readme_screenshot_is_current(self) -> None:
        with Image.open(ROOT / "site" / "assets" / "showcase" / "studio.png") as im:
            self.assertGreaterEqual(im.size, (1280, 800))  # current Studio showcase capture

    def test_manifest_ships_the_manual(self) -> None:
        text = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("recursive-include docs/manual *.md *.json *.png *.gif", text)
        self.assertIn("recursive-include docs/manual/_tools *.py", text)

    def test_changelog_unreleased(self) -> None:
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertLess(text.index("## [Unreleased]"), text.index("## [1.0.0]"))
        self.assertIn("AssetExistsError", text[text.index("## [1.0.0]") : text.index("## [0.9.0]")])



# ================================================================== integration pass (cross-track changes)

class FormatsParamTest(TmpCase):
    def test_cli_formats_param(self) -> None:
        frames = self.dir / "f"
        _sprite(frames / "idle.png")
        for formats in ("bogus", ","):
            with self.subTest(formats=formats):
                code, res, _ = run_cli("export", frames, "--out-dir", self.dir / "o", "--formats", formats)
                self.assertEqual(code, 2, res)
                self.assertEqual(res["error"]["param"], "formats")

    def test_mcp_export_params(self) -> None:
        frames = self.dir / "f"
        _sprite(frames / "idle.png")
        base = {"inputs": str(frames), "out_dir": str(self.dir / "o")}
        rep, _, is_err = mcp_server.call_tool_sync("mode8_export", {**base, "formats": "atlas,bogus"})
        self.assertTrue(is_err)
        self.assertEqual(rep["error"]["param"], "formats")
        for kw, param in (({"facing": "up"}, "facing"), ({"guid_namespace": 5}, "guid_namespace"),
                          ({"formats": ""}, "formats"), ({"animations": [1]}, "animations")):
            with self.subTest(kw=kw), self.assertRaises(InputError) as cm:
                mcp_server.tool_export(str(frames), str(self.dir / "o"), **kw)
            self.assertEqual(cm.exception.extra.get("param"), param)


class AnimTimingSidecarTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.master = self.dir / "m.png"
        code, res, _ = run_cli("draft", "knight_right", "--palette", "nes_crimson_hero", "--out", self.master)
        self.assertEqual(code, 0, res)

    def test_anim_parts_writes_the_sidecar(self) -> None:
        parts = self.dir / "p.png"
        code, res, _ = run_cli("parts", self.master, "--rig", "humanoid", "--out", parts)
        self.assertEqual(code, 0, res)
        code, res, _ = run_cli("anim", self.master, "--rig", "humanoid", "--parts", parts, "--out-dir",
                               self.dir / "fp", "--prefix", "hero")
        self.assertEqual(code, 0, res)
        sidecar = Path(res["timing_sidecar"])
        self.assertEqual(sidecar, self.dir / "fp" / "hero.anim.json")
        doc = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(doc["animations"]["attack"]["fps"], res["animations"]["attack"]["fps"])
        self.assertEqual(doc["frames"]["idle"], "hero_idle.png")
        self.assertEqual(doc["rig"], res["rig"])  # sidecar and stdout name the rig the same way
        # export reads it: the per-animation fps survives
        code, exp, _ = run_cli("export", self.dir / "fp", "--out-dir", self.dir / "e", "--name", "hero",
                               "--formats", "atlas")
        self.assertEqual(code, 0, exp)
        self.assertEqual(exp["timing_sidecar"], str(sidecar))

    def test_anim_parts_rig_errors_name_the_flag(self) -> None:
        parts = self.dir / "p.png"
        run_cli("parts", self.master, "--rig", "humanoid", "--out", parts)
        rig_file = self.dir / "rig.json"  # a valid box rig, but not a parts rig (no part_ids)
        rig_file.write_text(json.dumps({"name": "box_rig", "parts": {"torso": {"box": [0.0, 0.0, 1.0, 1.0]}},
                                        "frames": {"idle": {"ops": [{"part": "torso"}]}}}), encoding="utf-8")
        code, res, _ = run_cli("anim", self.master, "--rig-file", rig_file, "--parts", parts, "--out-dir",
                               self.dir / "fr")
        self.assertEqual(code, 2, res)
        self.assertIn("part_ids", res["error"]["msg"])
        self.assertEqual(res["error"]["param"], "rig_file")

    def test_import_png_folder_reads_the_sidecar(self) -> None:
        code, anim, _ = run_cli("anim", self.master, "--rig", "humanoid", "--out-dir", self.dir / "f",
                                "--prefix", "hero")
        self.assertEqual(code, 0, anim)
        want = {k: v["fps"] for k, v in anim["animations"].items()}
        # T2: the humanoid attack is 8 fps now (the inference default); its walk is 10 (re-inferred: 8)
        self.assertEqual(want["walk"], 10)
        root = self.dir / "proj"
        init_project(root)
        size = tuple(Image.open(self.master).size)  # BC10: knight_right is 64x72
        _sprite(self.dir / "f" / "hero_extra_0.png", size)  # a loose frame the sidecar does not cover
        _sprite(self.dir / "f" / "hero_extra_1.png", size)
        code, res, _ = run_cli("import", self.dir / "f", "--project-root", root, "--name", "hero")
        self.assertEqual(code, 0, res)
        got = {k: v["fps"] for k, v in res["animations"].items()}
        self.assertEqual({k: got[k] for k in want}, want)  # walk stays 10 (was re-inferred as 8)
        self.assertEqual(res["animations"]["attack"].get("durations"), [2, 1, 2])  # the sidecar's ticks too
        self.assertIn("extra", got)  # uncovered frames are still grouped by name
        code, res, _ = run_cli("import", self.dir / "f", "--project-root", root, "--name", "other")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["animations"]["hero_walk"]["fps"], 10)


@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
class StudioRigParamTest(TmpCase):
    def test_rig_errors_name_the_body_field(self) -> None:
        root = self.dir / "p"
        init_project(root)
        app = create_app(root, allowed_hosts=["testserver"], token=TOKEN, enable_watcher=False)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                self.assertEqual(client.post("/api/assets", headers=H, json={"name": "hero",
                                                                             "archetype": "knight_right"})
                                 .status_code, 201)
                bad_spec = {"name": "x", "parts": {}, "frames": {"a": []}}
                for body in ({"rig": bad_spec, "use_parts": False}, {"rig": "no_such_rig"}):
                    with self.subTest(body=body):
                        r = client.post("/api/assets/hero/rig", headers=H, json=body)
                        self.assertEqual(r.status_code, 400, r.text)
                        self.assertEqual(r.json()["error"]["param"], "rig")
        finally:
            app.state.studio.jobs.shutdown(wait=True)


class RecolorShaderLightnessTest(TmpCase):
    def test_shader_matches_recolored_pngs(self) -> None:
        from mode8.recolor import _hex

        im = Image.new("RGBA", (6, 4), (0, 0, 0, 0))
        for x, col in enumerate([(24, 24, 72), (60, 60, 160), (120, 120, 220), (200, 40, 40), (240, 160, 160)]):
            for y in range(4):
                im.putpixel((x, y), col + (255,))
        src = self.dir / "in" / "hero.png"
        src.parent.mkdir()
        im.save(src)
        code, res, _ = run_cli("recolor", src, "--out-dir", self.dir / "o", "--target-palette", "nes_bone_knight",
                               "--shader")
        self.assertEqual(code, 0, res)
        lut = res["shader"]["mappings"]["nes_bone_knight"]
        out = Image.open(res["files"][0]).convert("RGBA")
        for x in range(5):
            s_col, o_col = im.getpixel((x, 0))[:3], out.getpixel((x, 0))[:3]
            self.assertEqual(lut[_hex(s_col)], _hex(o_col), x)
        rep, _, is_err = mcp_server.call_tool_sync("mode8_recolor", {
            "inputs": str(src), "out_dir": str(self.dir / "m"), "target_palette": "nes_bone_knight", "shader": True})
        self.assertFalse(is_err, rep)
        self.assertEqual(rep["shader"]["mappings"]["nes_bone_knight"], lut)


class PixelizeDespillTest(TmpCase):
    def test_flag_and_param(self) -> None:
        src = _sprite(self.dir / "s.png", (16, 16))
        # BC-T1a: `--bg corners` is `--bg transparent` (same concept, one name)
        code, res, _ = run_cli("pixelize", src, "--out", self.dir / "a.png", "--size", "8x8", "--bg", "transparent")
        self.assertEqual(code, 0, res)
        self.assertIs(res["despill"], True)
        code, res, _ = run_cli("pixelize", src, "--out", self.dir / "b.png", "--size", "8x8", "--no-despill")
        self.assertEqual(code, 0, res)
        self.assertIs(res["despill"], False)
        rep, _, is_err = mcp_server.call_tool_sync("mode8_pixelize", {"source": src, "out": str(self.dir / "c.png"),
                                                                      "size": "8x8", "despill": False})
        self.assertFalse(is_err, rep)
        self.assertIs(rep["despill"], False)
        self.assertTrue(mcp_server._tool_specs()["mode8_pixelize"]["schema"]["properties"]["despill"]["default"])

    def test_gen_corner_fallback_despills(self) -> None:
        # BC-T1a: gen keys the background by the color it measures on the render (an opaque background
        # that is not the requested key included), and the despill choice reaches that keying step.
        import numpy as np
        from mode8 import pixelize as pz

        im = Image.new("RGB", (64, 64), (90, 200, 90))  # an opaque background that is not the key color
        im.paste((224, 48, 40), (16, 16, 48, 48))
        for despill in (False, True):
            out, info = pz.pixelize_render(im, (16, 16), transparent=True, key_color=None, colors=4,
                                           despill=despill)
            arr = np.asarray(out)
            self.assertEqual(info["bg_color"], "#5ac85a")
            self.assertEqual((int(arr[0, 0, 3]), int(arr[8, 8, 3])), (0, 255))
        calls = []
        real = pz.pixelize_render

        def spy(*a, **kw):
            calls.append(kw)
            return real(*a, **kw)

        buf = io.BytesIO()
        im.save(buf, "PNG")

        def fake_render(index, pid, raw_path, *a, **kw):  # stands in for polling ComfyUI
            Path(raw_path).write_bytes(buf.getvalue())

        with mock.patch.object(pz, "pixelize_render", spy), mock.patch.object(gen, "check_comfy"), \
                mock.patch.object(gen, "_submit", return_value="p0"), mock.patch.object(gen, "_render_one", fake_render):
            for despill in (False, True):
                gen.generate_asset("red block", str(self.dir / f"g_{despill}.png"), preset="style", size=(16, 16),
                                   bg="transparent", n=1, seed=1, despill=despill)
        self.assertEqual([(c["despill"], c["transparent"]) for c in calls], [(False, True), (True, True)])


class PaletteParamTest(TmpCase):
    def test_recolor_palette_params(self) -> None:
        src = _sprite(self.dir / "s.png")
        for flag, param in (("--target-palette", "target_palette"), ("--source-palette", "source_palette")):
            with self.subTest(flag=flag):
                argv = ["recolor", src, "--out-dir", self.dir / "o", "--target-palette", "nes_bone_knight", flag,
                        "no_such_palette"]
                code, res, _ = run_cli(*argv)
                self.assertEqual(code, 2, res)
                self.assertEqual(res["error"]["param"], param)
                rep, _, is_err = mcp_server.call_tool_sync("mode8_recolor", {
                    "inputs": src, "out_dir": str(self.dir / "m"), "target_palette": "nes_bone_knight",
                    param: "no_such_palette"})
                self.assertTrue(is_err)
                self.assertEqual(rep["error"]["param"], param)
        code, res, _ = run_cli("recolor", src, "--out-dir", self.dir / "o", "--shader", "--variants", "a=nope")
        self.assertEqual((code, res["error"]["param"]), (2, "variants"))
        code, res, _ = run_cli("lint", src, "--palette", "no_such_palette")
        self.assertEqual((code, res["error"]["param"]), (2, "palette"))


class ReadmeVerifyTextTest(unittest.TestCase):
    def test_check_anim_text_is_current(self) -> None:
        for doc in ("README.md", "SKILL.md"):
            text = (ROOT / doc).read_text(encoding="utf-8")
            with self.subTest(doc=doc):
                self.assertNotIn("exits `1` with a `foot_drift` issue", text)
                self.assertNotIn("flags `foot_drift` on frames that leave the ground on purpose", text)
                self.assertIn("--check-anim --include-root", text)
                self.assertIn("skipped_checks", text)
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertNotIn("_to be filled in", changelog)


if __name__ == "__main__":
    unittest.main()


class LeadFollowupTest(TmpCase):
    def test_output_name_errors_carry_param(self) -> None:
        with self.assertRaises(InputError) as cm:
            mode8.errors.validate_output_name("../x", "export name")
        self.assertEqual(cm.exception.extra["param"], "name")
        with self.assertRaises(InputError) as cm:
            mode8.errors.validate_output_name("..", "--prefix")
        self.assertEqual(cm.exception.extra["param"], "prefix")

    def test_anim_without_rig_names_the_param(self) -> None:
        master = _sprite(self.dir / "m.png")
        code, res, _ = run_cli("anim", master, "--out-dir", self.dir / "o")
        self.assertEqual(code, 2, res)
        self.assertEqual(res["error"]["param"], "rig")
