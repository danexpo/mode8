"""Offline tests for the Mode 8 stdio MCP server (`mode8.mcp_server`).

Tools and resources are exercised directly through the server's registered MCP handlers, plus one
full in-memory client <-> server round-trip. No GPU, ComfyUI, or network access is required.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import inspect
import socket
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8 import mcp_server
from mode8.project import Mode8Project, init_project

sys.path.insert(0, str(Path(__file__).resolve().parent))
from timeouts import TimeLimitMixin  # noqa: E402

try:
    import mcp.types as mcp_types

    HAS_MCP = True
except Exception:  # noqa: BLE001
    HAS_MCP = False

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "artkit" / "palettes" / "nes_crimson_hero.gpl")

EXPECTED_TOOLS = {
    "mode8_draft",
    "mode8_gen",
    "mode8_inpaint",  # round 2 (T9-8)
    "mode8_icons",  # round 2 (T1-6)
    "mode8_anim",
    "mode8_tile",
    "mode8_autotile",  # round 2 (T9-8)
    "mode8_export",
    "mode8_maps",
    "mode8_import",
    "mode8_lint",
    "mode8_pixelize",
    "mode8_doctor",
    "mode8_verify",
    "mode8_check_animation",
    "mode8_recolor",
    "mode8_fx",
    "mode8_ui",
    "mode8_font",
    "mode8_compose_vn",
    "mode8_compose_iso",
    "mode8_project_info",
    "mode8_project_get_asset",
    "mode8_project_create_asset",
    "mode8_project_save_master",
    "mode8_project_save_override",
    "mode8_project_history",
    "mode8_project_undo",
    "mode8_project_redo",
    "mode8_project_layers",
    "mode8_project_save_layer",
    "mode8_project_edit_layers",
    "mode8_project_init",
}
EXPECTED_RESOURCES = {"mode8://palettes", "mode8://archetypes"}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _run(coro):
    return asyncio.run(coro)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EncodeHelpersTest(unittest.TestCase):
    """SDK-independent helpers must work even without `mcp` installed."""

    def test_preview_zoom_upscales_tiny_sprites(self):
        im = Image.new("RGBA", (32, 36), (200, 40, 40, 255))
        data, size = mcp_server.encode_png_preview(im)
        raw = base64.b64decode(data)
        self.assertTrue(raw.startswith(PNG_MAGIC))
        self.assertEqual(size, [32 * 7, 36 * 7])  # 256 // 36 == 7
        with Image.open(io.BytesIO(raw)) as decoded:
            self.assertEqual(decoded.size, (224, 252))
            # Nearest-neighbor: still exactly one color.
            self.assertEqual(len(decoded.convert("RGBA").getcolors()), 1)

    def test_explicit_zoom_and_large_images(self):
        _, size = mcp_server.encode_png_preview(Image.new("RGBA", (10, 8)), zoom=4)
        self.assertEqual(size, [40, 32])
        _, size = mcp_server.encode_png_preview(Image.new("RGB", (512, 300)))
        self.assertEqual(size, [512, 300])

    def test_resources_without_sdk(self):
        doc = json.loads(mcp_server.read_resource_json("mode8://palettes"))
        self.assertIs(doc["ok"], True)  # the Studio GET /api/palettes shape
        pals = doc["palettes"]
        names = {p["name"] for p in pals}
        self.assertIn("nes_crimson_hero", names)
        for p in pals:
            self.assertTrue(p["colors"])
            for c in p["colors"]:
                self.assertRegex(c, r"^#[0-9a-f]{6}$")
        arche = json.loads(mcp_server.read_resource_json("mode8://archetypes"))
        self.assertIn("humanoid_right", arche["archetypes"])
        self.assertIn("brick", arche["tile_kinds"])
        self.assertIn("humanoid", arche["rigs"])
        self.assertIn("idle", arche["rigs"]["humanoid"]["frames"])
        with self.assertRaises(ValueError):
            mcp_server.read_resource_json("mode8://nope")

    def test_sync_dispatch_reports_errors_as_json(self):
        report, previews, is_error = mcp_server.call_tool_sync("mode8_nope", {})
        self.assertTrue(is_error)
        self.assertFalse(report["ok"])
        report, _, is_error = mcp_server.call_tool_sync("mode8_draft", {"archetype": "dragon", "out": "x.png"})
        self.assertTrue(is_error)
        self.assertEqual(report["error"]["type"], "InputError")

    def test_tool_catalog_schemas_match_signatures(self):
        specs = mcp_server._tool_specs()
        self.assertEqual(set(specs), EXPECTED_TOOLS)
        self.assertEqual(list(specs), list(mcp_server.TOOL_NAMES))
        try:
            import jsonschema
        except ImportError:  # pragma: no cover - jsonschema ships with the mcp SDK
            jsonschema = None
        for name, spec in specs.items():
            with self.subTest(tool=name):
                schema = spec["schema"]
                self.assertTrue(name.startswith("mode8_"))
                self.assertTrue(spec["description"].strip())
                self.assertEqual(schema["type"], "object")
                self.assertIs(schema["additionalProperties"], False)
                json.dumps(schema)
                if jsonschema is not None:
                    jsonschema.Draft202012Validator.check_schema(schema)
                params = inspect.signature(spec["fn"]).parameters
                props = set(schema["properties"])
                self.assertEqual(props, set(params), "schema properties must mirror the tool function")
                no_default = {k for k, p in params.items() if p.default is inspect.Parameter.empty}
                self.assertEqual(set(schema["required"]), no_default)
                for key, prop in schema["properties"].items():
                    if "default" in prop and jsonschema is not None:
                        jsonschema.Draft202012Validator(prop).validate(prop["default"])
                    if "default" in prop and params[key].default is not inspect.Parameter.empty:
                        self.assertEqual(prop["default"], params[key].default, f"{name}.{key} default")
        for name in EXPECTED_TOOLS:
            if name.startswith("mode8_project_"):
                self.assertIn(name, mcp_server._THREADED_TOOLS)

    def test_gen_key_color_passthrough(self):
        calls = {}

        def old_gen(prompt, out_path, palette_path=None, preset=None, draft_path=None, ref_path=None, size=None,
                    bg=None, n=3, seed=None, outline_black=None, sheet_path=None, keep_candidates=None, *,
                    art_type=None, colors=None, metric=None, dither=None, tile_x=None, tile_y=None):
            calls["old"] = True
            return {"out": out_path}

        def new_gen(prompt, out_path, palette_path=None, preset=None, draft_path=None, ref_path=None, size=None,
                    bg=None, n=3, seed=None, outline_black=None, sheet_path=None, keep_candidates=None, *,
                    art_type=None, colors=None, metric=None, dither=None, tile_x=None, tile_y=None, key_color="auto"):
            calls["key_color"] = key_color
            return {"out": out_path}

        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "g.png")
            Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(out)
            base = {"prompt": "x", "out": out, "palette": HERO_PAL, "draft": out}  # kleinedit needs a draft
            with mock.patch("mode8.gen.generate_asset", old_gen):
                report, _, is_error = mcp_server.call_tool_sync("mode8_gen", base)
                self.assertFalse(is_error, report)
                self.assertTrue(calls.pop("old"))
                report, _, is_error = mcp_server.call_tool_sync("mode8_gen", {**base, "key_color": "#ff00ff"})
                self.assertTrue(is_error)
                self.assertIn("key_color", report["error"]["msg"])
            with mock.patch("mode8.gen.generate_asset", new_gen):
                self.assertFalse(mcp_server.call_tool_sync("mode8_gen", base)[2])
                self.assertEqual(calls.pop("key_color"), "auto")
                self.assertFalse(mcp_server.call_tool_sync("mode8_gen", {**base, "key_color": "#00ff00"})[2])
                self.assertEqual(calls.pop("key_color"), "#00ff00")


@unittest.skipUnless(HAS_MCP, "mcp SDK not installed")
class McpServerTest(TimeLimitMixin, unittest.TestCase):
    time_limit = 120  # mode8_gen talks to a mock ComfyUI

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.server = mcp_server.create_server()

    def tearDown(self):
        self.tmp.cleanup()

    # -- handler plumbing ---------------------------------------------------------------------

    def _handler(self, method: str):
        entry = self.server.get_request_handler(method)
        self.assertIsNotNone(entry, f"no handler registered for {method}")
        return entry

    def call(self, name: str, args: dict, expect_error: bool = False) -> tuple[dict, list]:
        entry = self._handler("tools/call")
        params = entry.params_type.model_validate({"name": name, "arguments": args})
        result = _run(entry.handler(None, params))
        self.assertIsInstance(result, mcp_types.CallToolResult)
        self.assertEqual(bool(result.is_error), expect_error, result.content[0].text)
        self.assertIsInstance(result.content[0], mcp_types.TextContent)
        report = json.loads(result.content[0].text)
        self.assertEqual(report["ok"], not expect_error)
        images = [c for c in result.content[1:] if isinstance(c, mcp_types.ImageContent)]
        self.assertEqual(len(images), len(result.content) - 1)
        return report, images

    def assert_png(self, image, min_side: int = 1) -> Image.Image:
        self.assertEqual(image.type, "image")
        self.assertEqual(image.mime_type, "image/png")
        raw = base64.b64decode(image.data, validate=True)
        self.assertTrue(raw.startswith(PNG_MAGIC))
        im = Image.open(io.BytesIO(raw))
        im.load()
        self.assertGreaterEqual(max(im.size), min_side)
        return im

    def read(self, uri: str):
        entry = self._handler("resources/read")
        params = entry.params_type.model_validate({"uri": uri})
        result = _run(entry.handler(None, params))
        self.assertEqual(len(result.contents), 1)
        content = result.contents[0]
        self.assertEqual(str(content.uri), uri)
        self.assertEqual(content.mime_type, "application/json")
        return json.loads(content.text)

    def _draft(self, name: str = "hero.png", archetype: str = "humanoid_right") -> Path:
        out = self.dir / name
        self.call("mode8_draft", {"archetype": archetype, "out": str(out), "palette": HERO_PAL})
        return out

    # -- listing ------------------------------------------------------------------------------

    def test_create_server_and_list_tools(self):
        self.assertEqual(self.server.name, "mode8")
        result = _run(self._handler("tools/list").handler(None, None))
        tools = {t.name: t for t in result.tools}
        self.assertEqual(set(tools), EXPECTED_TOOLS)
        self.assertEqual(set(mcp_server.TOOL_NAMES), EXPECTED_TOOLS)
        for t in tools.values():
            self.assertTrue(t.description)
            self.assertEqual(t.input_schema["type"], "object")
        gen_schema = tools["mode8_gen"].input_schema
        self.assertEqual(set(gen_schema["required"]), {"prompt", "out"})
        props = gen_schema["properties"]
        for key in ("palette", "art_type", "colors", "metric", "dither", "tile_x", "tile_y", "bg", "outline_black"):
            self.assertIn(key, props)
        # BC (T1-7 / D2): the `tile` art type is removed (terrain is procedural: mode8 tile / autotile)
        self.assertEqual(props["art_type"]["enum"],
                         ["sprite", "portrait", "isometric", "topdown", "scene", "icon", "pc98", "vn_bust", None])
        self.assertIn("oklab", props["metric"]["enum"])
        self.assertIn("bayer4", props["dither"]["enum"])
        self.assertEqual(set(props["bg"]["enum"]), {"transparent", "fill", "keep", None})  # T1-5 (BC)
        self.assertEqual(props["colors"]["minimum"], 1)
        self.assertEqual(props["outline_black"]["type"], ["boolean", "null"])
        self.assertIn("all", tools["mode8_doctor"].input_schema["properties"]["preset"]["enum"])
        self.assertIn("humanoid_right", tools["mode8_draft"].input_schema["properties"]["archetype"]["enum"])

    def test_list_resources(self):
        result = _run(self._handler("resources/list").handler(None, None))
        uris = {str(r.uri) for r in result.resources}
        self.assertEqual(uris, EXPECTED_RESOURCES)
        for r in result.resources:
            self.assertEqual(r.mime_type, "application/json")

    # -- resources ----------------------------------------------------------------------------

    def test_read_palettes_resource(self):
        doc = self.read("mode8://palettes")
        self.assertIs(doc["ok"], True)
        pals = doc["palettes"]

        by_name = {p["name"]: p for p in pals}
        self.assertIn("nes_crimson_hero", by_name)
        hero = by_name["nes_crimson_hero"]
        self.assertEqual(hero["count"], len(hero["colors"]))
        self.assertTrue(all(c.startswith("#") and len(c) == 7 for c in hero["colors"]))

    def test_read_archetypes_resource(self):
        data = self.read("mode8://archetypes")
        self.assertIn("knight_left", data["archetypes"])
        self.assertIn("torch", data["animated_tile_kinds"])
        self.assertGreaterEqual(set(data["rigs"]), {"humanoid", "quadruped", "boss_quadruped", "flyer"})

    # -- tools --------------------------------------------------------------------------------

    def test_draft_returns_json_and_4x_preview(self):
        out = self.dir / "draft.png"
        report, images = self.call("mode8_draft", {"archetype": "humanoid_right", "out": str(out), "palette": "nes_crimson_hero"})
        self.assertTrue(out.is_file())
        self.assertEqual(report["archetype"], "humanoid_right")
        w, h = report["size"]
        self.assertEqual(len(images), 1)
        self.assertEqual(self.assert_png(images[0]).size, (w * 4, h * 4))

    def test_draft_size_override(self):
        out = self.dir / "slime.png"
        report, images = self.call("mode8_draft", {"archetype": "slime", "out": str(out), "size": "20x20"})
        self.assertEqual(report["size"], [20, 20])
        self.assertEqual(self.assert_png(images[0]).size, (80, 80))

    def test_tile_returns_json_and_zoomed_preview(self):
        out = self.dir / "brick.png"
        report, images = self.call("mode8_tile", {"kind": "brick", "out": str(out), "palette": HERO_PAL})
        self.assertTrue(out.is_file())
        self.assertEqual(report["kind"], "brick")
        w, h = report["size"]
        im = self.assert_png(images[0])
        self.assertGreater(im.width, w)
        self.assertEqual(im.width % w, 0)
        self.assertEqual(im.height % h, 0)

    def test_animated_tile_preview_shows_all_frames(self):
        out = self.dir / "torch.png"
        report, images = self.call("mode8_tile", {"kind": "torch", "out": str(out)})
        self.assertGreater(len(report["files"]), 1)
        self.assert_png(images[0])

    def test_anim_returns_json_and_strip(self):
        master = self._draft()
        out_dir = self.dir / "frames"
        sheet = self.dir / "strip.png"
        report, images = self.call(
            "mode8_anim",
            {"master": str(master), "out_dir": str(out_dir), "rig": "humanoid", "prefix": "hero", "sheet": str(sheet)},
        )
        self.assertTrue(sheet.is_file())
        self.assertIn("idle", report["frame_names"])
        self.assertTrue(all(Path(f).is_file() for f in report["frames"]))
        strip = self.assert_png(images[0])
        with Image.open(sheet) as s:
            self.assertEqual(strip.size, s.size)

    def test_anim_without_sheet_builds_inline_strip_and_filters_frames(self):
        master = self._draft()
        report, images = self.call(
            "mode8_anim",
            {"master": str(master), "out_dir": str(self.dir / "f2"), "rig": "humanoid", "frames": "idle,walk"},
        )
        self.assertEqual(len(images), 1)
        strip = self.assert_png(images[0])
        self.assertGreater(strip.width, strip.height)
        from mode8.anim import RIG_ANIMATIONS

        wanted = {f for a in ("idle", "walk") for f in RIG_ANIMATIONS["humanoid"][a]["frames"]}
        self.assertEqual(wanted, {"idle", "idle_1", "idle_2", "idle_3", *(f"walk_{i}" for i in range(6))})  # T2
        self.assertEqual(set(Path(f).stem.split("_", 1)[1] for f in report["frames"]), wanted)

    def test_anim_requires_rig(self):
        master = self._draft()
        report, images = self.call("mode8_anim", {"master": str(master), "out_dir": str(self.dir / "x")}, expect_error=True)
        self.assertEqual(images, [])
        self.assertIn("rig", report["error"]["msg"])

    def test_export_returns_json_and_atlas(self):
        master = self._draft()
        frames_dir = self.dir / "frames"
        self.call("mode8_anim", {"master": str(master), "out_dir": str(frames_dir), "rig": "humanoid", "prefix": "hero"})
        out_dir = self.dir / "export"
        report, images = self.call(
            "mode8_export",
            {"inputs": str(frames_dir), "out_dir": str(out_dir), "name": "hero", "formats": ["atlas", "godot", "gif"]},
        )
        self.assertTrue((out_dir / "hero_atlas.png").is_file())
        self.assertTrue((out_dir / "hero_atlas.json").is_file())
        self.assertTrue((out_dir / "hero.tres").is_file())
        self.assertTrue((out_dir / "hero.gif").is_file())
        self.assertGreater(report["frame_count"], 1)
        atlas = self.assert_png(images[0])
        aw, ah = report["atlas"]["size"]
        self.assertEqual(atlas.width % aw, 0)
        self.assertEqual(atlas.height % ah, 0)

    def _dirty_sprite(self) -> Path:
        """Hero draft with semi-transparent and off-palette pixels injected."""
        path = self._draft("dirty.png")
        im = Image.open(path).convert("RGBA")
        px = im.load()
        opaque = [(x, y) for y in range(im.height) for x in range(im.width) if px[x, y][3] == 255]
        x0, y0 = opaque[len(opaque) // 2]
        px[x0, y0] = (px[x0, y0][0], px[x0, y0][1], px[x0, y0][2], 180)
        x1, y1 = opaque[len(opaque) // 3]
        px[x1, y1] = (1, 254, 3, 255)
        im.save(path)
        return path

    def test_lint_reports_structured_pixels(self):
        sprite = self._dirty_sprite()
        report, images = self.call("mode8_lint", {"sprite": str(sprite), "palette": HERO_PAL})
        self.assertEqual(images, [])
        self.assertFalse(report["pass"])
        rules = {e["rule"]: e for e in report["errors"]}
        self.assertIn("alpha", rules)
        self.assertIn("palette", rules)
        for rule in ("alpha", "palette"):
            pixels = rules[rule]["pixels"]
            self.assertTrue(pixels)
            self.assertTrue(all(isinstance(p, list) and len(p) == 2 for p in pixels))

    def test_lint_fix_repairs_sprite(self):
        sprite = self._dirty_sprite()
        fixed = self.dir / "fixed.png"
        report, _ = self.call("mode8_lint", {"sprite": str(sprite), "palette": HERO_PAL, "fix": True, "out": str(fixed)})
        self.assertTrue(fixed.is_file())
        self.assertEqual(report["out"], str(fixed))
        self.assertGreaterEqual(report["fixed"]["alpha_binarized"], 1)
        self.assertGreaterEqual(report["fixed"]["palette_snapped"], 1)
        self.assertNotIn("alpha", {e["rule"] for e in report["errors"]})
        self.assertNotIn("palette", {e["rule"] for e in report["errors"]})
        self.assertTrue(report["pass"], report["errors"])

    def test_pixelize_returns_json_and_zoomed_preview(self):
        src = self.dir / "big.png"
        big = Image.new("RGBA", (128, 128), (255, 0, 255, 255))
        for y in range(32, 96):
            for x in range(32, 96):
                big.putpixel((x, y), (180, 30, 40, 255) if x < 64 else (240, 200, 160, 255))
        big.save(src)
        out = self.dir / "small.png"
        report, images = self.call(
            "mode8_pixelize",
            {"source": str(src), "out": str(out), "size": [16, 16], "palette": "nes_crimson_hero", "bg": "transparent"},
        )
        self.assertTrue(out.is_file())
        self.assertEqual(report["size"], [16, 16])
        self.assertEqual(self.assert_png(images[0]).size, (256, 256))

    def test_verify_returns_json_report(self):
        assets = self.dir / "assets"
        assets.mkdir()
        self.call("mode8_draft", {"archetype": "flyer", "out": str(assets / "bat.png"), "palette": HERO_PAL})
        report, images = self.call("mode8_verify", {"assets_dir": str(assets), "palette": HERO_PAL})
        self.assertEqual(images, [])
        self.assertTrue(report["pass"], report)
        self.assertEqual(report["assets_checked"], 1)

    def test_verify_requires_target(self):
        report, _ = self.call("mode8_verify", {}, expect_error=True)
        self.assertEqual(report["error"]["type"], "InputError")

    def test_doctor_unreachable_port(self):
        url = f"http://127.0.0.1:{_free_port()}"
        report, images = self.call("mode8_doctor", {"comfy_url": url, "preset": "kleinedit"})
        self.assertEqual(images, [])
        self.assertFalse(report["reachable"])
        self.assertFalse(report["pass"])
        self.assertNotIn("ready", report)
        self.assertEqual(report["comfy_url"], url)
        self.assertNotIn("error", report)  # reserved for the failure envelope
        self.assertEqual(set(report["failure"]), {"type", "msg"})
        self.assertTrue(report["hints"])

    def test_gen_errors_cleanly_without_draft(self):
        report, images = self.call(
            "mode8_gen",
            {"prompt": "a knight", "out": str(self.dir / "g.png"), "palette": HERO_PAL, "preset": "kleinedit"},
            expect_error=True,
        )
        self.assertEqual(images, [])
        self.assertEqual(report["tool"], "mode8_gen")

    def test_gen_without_palette_or_colors_uses_an_auto_palette(self):
        # BC4: no palette and no colors is an auto palette of the art type's color count, not an error
        from mode8 import gen

        out = self.dir / "t.png"
        Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(out)
        with mock.patch.object(gen, "generate_asset", return_value={"out": str(out), "pass": True}) as spy:
            report, images = self.call("mode8_gen", {"prompt": "a potion", "out": str(out), "art_type": "icon"})
        kw = spy.call_args.kwargs
        self.assertIsNone(kw["palette_path"])
        self.assertIsNone(kw["colors"])
        self.assertEqual(kw["art_type"], "icon")
        self.assertEqual(len(images), 1)

    def test_gen_forwards_new_options(self):
        from mode8 import gen

        out = self.dir / "scene.png"
        Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(out)
        fake = {"out": str(out), "lint_pass": True}
        with mock.patch.object(gen, "generate_asset", return_value=fake) as spy:
            report, images = self.call("mode8_gen", {
                "prompt": "harbor at night", "out": str(out), "art_type": "scene", "colors": 12,
                "metric": "oklab", "dither": "bayer4", "tile_x": True, "bg": "keep", "size": "320x180",
            })
            kw = spy.call_args.kwargs
            self.assertIsNone(kw["palette_path"])
            self.assertEqual((kw["art_type"], kw["colors"], kw["metric"], kw["dither"]), ("scene", 12, "oklab", "bayer4"))
            self.assertEqual((kw["tile_x"], kw["tile_y"], kw["bg"], kw["outline_black"], kw["preset"]),
                             (True, None, "keep", None, None))
            self.assertEqual(kw["size"], (320, 180))
            self.assertEqual(len(images), 1)

            self.call("mode8_gen", {"prompt": "knight", "out": str(out), "palette": HERO_PAL, "draft": str(out)})
            kw = spy.call_args.kwargs
            # BC7: no art type no longer forces a black outline; None = outline only where the art has none
            self.assertEqual((kw["outline_black"], kw["art_type"], kw["colors"]), (None, None, None))
            self.assertTrue(kw["palette_path"].endswith("nes_crimson_hero.gpl"))
            # BC2 / BC5 / BC6 / BC9 options: auto render size, repaint prompt, advisory pose match, backend wait
            self.assertEqual((kw["res"], kw["prompt_mode"], kw["min_pose_match"], kw["backend_wait_s"]),
                             (None, "auto", None, gen.BACKEND_WAIT_S))
            self.call("mode8_gen", {"prompt": "knight", "out": str(out), "palette": HERO_PAL, "res": 768,
                                    "prompt_mode": "raw", "min_pose_match": 0.6, "backend_wait": 5,
                                    "draft": str(out)})
            kw = spy.call_args.kwargs
            self.assertEqual((kw["res"], kw["prompt_mode"], kw["min_pose_match"], kw["backend_wait_s"]),
                             (768, "raw", 0.6, 5.0))
            report, _ = self.call("mode8_gen", {"prompt": "knight", "out": str(out), "prompt_mode": "verbatim"},
                                  expect_error=True)
            self.assertEqual(report["error"]["type"], "InputError")
            # kleinedit (the default preset) without a draft: refused before ComfyUI, naming the parameter
            report, _ = self.call("mode8_gen", {"prompt": "knight", "out": str(out)}, expect_error=True)
            self.assertEqual(report["error"].get("param"), "draft")

            self.call("mode8_gen", {"prompt": "gem", "out": str(out), "palette": HERO_PAL, "art_type": "icon",
                                    "outline_black": False})
            self.assertFalse(spy.call_args.kwargs["outline_black"])

    def test_gen_executes_against_mock_comfy(self):
        import os
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            from test_gen_doctor import MockComfy
        finally:
            sys.path.pop(0)
        comfy = MockComfy()
        self.addCleanup(comfy.close)
        out = self.dir / "icon.png"
        with mock.patch.dict(os.environ, {"COMFY_URL": comfy.url}):
            report, images = self.call("mode8_gen", {"prompt": "red potion", "out": str(out), "art_type": "icon",
                                                     "colors": 6, "n": 1, "seed": 4})
        from mode8 import gen

        # BC3: the icon canvas is 32x32; BC2: the style render is sized to it (not a fixed 1024)
        self.assertEqual((report["art_type"], report["preset"], report["size"]), ("icon", "style", [32, 32]))
        self.assertEqual((report["colors"], report["metric"], report["bg"]), (6, "oklab", "transparent"))
        self.assertEqual(report["outline"], "auto")  # BC7: outline only where the art has none
        rw, rh = report["render_size"]
        self.assertEqual(rw, rh)
        self.assertTrue(gen.STYLE_RENDER_MIN <= rw < gen.DEFAULT_RES, report["render_size"])
        self.assertTrue({"native_size", "block", "reduction", "grid_fit", "palette_fit"} <= set(report))
        self.assertTrue(out.is_file())
        self.assert_png(images[0])
        graph = next(iter(comfy.prompts.values()))
        self.assertIn("inventory icon", graph["pos"]["inputs"]["text"])


    # -- animation stability ------------------------------------------------------------------

    def _frames_dir(self, shift: tuple[int, int] = (0, 0)) -> Path:
        d = self.dir / "walk"
        d.mkdir(exist_ok=True)
        for i in range(4):
            a = np.zeros((24, 16, 4), dtype=np.uint8)
            dx, dy = shift if i == 2 else (0, 0)
            a[4 + dy:20 + dy, 5 + dx:11 + dx] = (180, 40, 40, 255)
            Image.fromarray(a, "RGBA").save(d / f"walk_{i}.png")
        return d

    def test_check_animation_stable_dir(self):
        d = self._frames_dir()
        report, images = self.call("mode8_check_animation", {"frames": str(d)})
        self.assertTrue(report["pass"], report["issues"])
        self.assertEqual(report["frame_count"], 4)
        self.assertEqual(report["reference"], "walk_0")
        self.assertTrue(all(f["file"].endswith(".png") for f in report["frames"]))
        self.assertEqual(len(images), 1)
        strip = self.assert_png(images[0])
        self.assertGreater(strip.width, strip.height)

    def test_check_animation_flags_drift_with_offset(self):
        d = self._frames_dir(shift=(2, 3))
        paths = [str(d / f"walk_{i}.png") for i in (0, 1, 2, 3)]
        report, images = self.call("mode8_check_animation", {"frames": paths, "max_foot_drift": 2})
        self.assertFalse(report["pass"])
        bad = report["frames"][2]
        self.assertEqual((bad["name"], bad["foot_drift_y"], bad["center_drift_x"]), ("walk_2", 3, 2.0))
        self.assertEqual(bad["suggested_offset"], [-2, -3])
        self.assertEqual([(i["frame"], i["kind"]) for i in report["issues"]], [("walk_2", "foot_drift")])
        self.assert_png(images[0])
        loose, _ = self.call("mode8_check_animation", {"frames": paths, "max_foot_drift": 3})
        self.assertTrue(loose["pass"])
        err, _ = self.call("mode8_check_animation", {"frames": str(self.dir / "missing")}, expect_error=True)
        self.assertEqual(err["error"]["type"], "NotFoundError")

    def test_verify_check_anim_flag(self):
        d = self._frames_dir(shift=(0, 3))
        report, _ = self.call("mode8_verify", {"assets_dir": str(d), "check_anim": True, "include_root": True})
        self.assertTrue(report["assets_pass"])
        self.assertFalse(report["animation_pass"])
        self.assertFalse(report["pass"])
        plain, _ = self.call("mode8_verify", {"assets_dir": str(d)})
        self.assertNotIn("animations", plain)
        # Default: loose root PNGs are not one animation; frame subdirectories are.
        # (1.0.1: comparing nothing is an InputError, not a pass with a warning)
        flat, _ = self.call("mode8_verify", {"assets_dir": str(d), "check_anim": True}, expect_error=True)
        self.assertEqual(flat["error"]["param"], "include_root")
        nested, _ = self.call("mode8_verify", {"assets_dir": str(d.parent), "check_anim": True})
        self.assertIn(d.name, nested["animations"])
        self.assertFalse(nested["animation_pass"])
        err, _ = self.call("mode8_verify", {"project_dir": str(self.dir), "probe_scene": "x.tscn",
                                            "check_anim": True}, expect_error=True)
        self.assertEqual(err["error"]["type"], "InputError")
        self.assertIn("assets_dir", err["error"]["msg"])

    # -- recolor / fx wrappers ----------------------------------------------------------------

    def test_recolor_and_fx_wrappers(self):
        seen = {}

        def recolor_sprites(inputs, out_dir, source_palette=None, target_palette=None, color_map=None, name=None):
            seen["recolor"] = dict(inputs=inputs, source_palette=source_palette, target_palette=target_palette,
                                   color_map=color_map, name=name)
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            files = []
            for i in range(2):
                f = Path(out_dir) / f"r{i}.png"
                Image.new("RGBA", (8, 8), (0, 200, 0, 255)).save(f)
                files.append(str(f))
            return {"files": files, "colors_mapped": 3}

        def generate_fx(kinds, out_dir, source=None, palette=None, frame_count=6, size=None, seed=0, prefix=None,
                        sheet=None):
            frames = frame_count
            seen["fx"] = dict(kinds=kinds, frames=frames, size=size, seed=seed, palette=palette)
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            files = []
            for i in range(frames):
                f = Path(out_dir) / f"fx_{i}.png"
                Image.new("RGBA", (8, 8), (255, 200, 0, 255)).save(f)
                files.append(str(f))
            if sheet:
                Image.new("RGBA", (8 * frames, 8), (255, 200, 0, 255)).save(sheet)
            return {"files": files, "sheet": sheet}

        fake_recolor = types.ModuleType("mode8.recolor")
        fake_recolor.recolor_sprites = recolor_sprites
        import mode8.fx as real_fx

        fake_fx = types.ModuleType("mode8.fx")
        fake_fx.generate_fx = generate_fx
        for const in ("FX_KINDS", "FX_MAX_FRAMES", "FX_MAX_SIDE", "FX_OUTLINES", "SPRITE_FX_KINDS",
                      "STANDALONE_FX_KINDS"):
            setattr(fake_fx, const, getattr(real_fx, const))
        with mock.patch.dict(sys.modules, {"mode8.recolor": fake_recolor, "mode8.fx": fake_fx}):
            report, images = self.call("mode8_recolor", {
                "inputs": [str(self._draft())], "out_dir": str(self.dir / "rc"),
                "source_palette": "nes_crimson_hero", "target_palette": "nes_crimson_hero",
                "color_map": '{"#ff0000": "#00ff00"}', "name": "green",
            })
            self.assertEqual(len(report["files"]), 2)
            self.assertEqual(seen["recolor"]["color_map"], {"#ff0000": "#00ff00"})
            self.assertTrue(seen["recolor"]["target_palette"].endswith("nes_crimson_hero.gpl"))
            strip = self.assert_png(images[0])
            self.assertGreater(strip.width, strip.height)  # 2 recolored files -> horizontal strip
            err, _ = self.call("mode8_recolor", {"inputs": str(self._draft()), "out_dir": str(self.dir)},
                               expect_error=True)
            self.assertIn("target_palette", err["error"]["msg"])
            err, _ = self.call("mode8_recolor", {"inputs": "x.png", "out_dir": str(self.dir)}, expect_error=True)
            self.assertEqual(err["error"]["type"], "NotFoundError")

            sheet = self.dir / "fx_sheet.png"
            report, images = self.call("mode8_fx", {"kinds": "impact,sparkle", "out_dir": str(self.dir / "fx"),
                                                    "frame_count": 4, "size": "8x8", "seed": 3, "sheet": str(sheet)})
            self.assertEqual(seen["fx"]["kinds"], ["impact", "sparkle"])
            self.assertEqual((seen["fx"]["frames"], seen["fx"]["size"], seen["fx"]["seed"]), (4, (8, 8), 3))
            self.assertEqual(len(report["files"]), 4)
            with Image.open(sheet) as sh:
                self.assertEqual(self.assert_png(images[0]).size, (sh.width * 8, sh.height * 8))
            report, images = self.call("mode8_fx", {"kinds": ["sparkle"], "out_dir": str(self.dir / "fx2"), "frame_count": 3})
            self.assertGreater(self.assert_png(images[0]).width, self.assert_png(images[0]).height)

    # -- project co-editing -------------------------------------------------------------------

    def _project(self) -> Path:
        root = self.dir / "proj"
        init_project(root, name="demo")
        return root

    def _save_png(self, im: Image.Image, name: str) -> str:
        path = self.dir / name
        im.save(path)
        return str(path)

    def test_project_info_requires_mode8_toml(self):
        report, images = self.call("mode8_project_info", {"project_root": str(self.dir)}, expect_error=True)
        self.assertEqual(report["error"]["type"], "NotFoundError")
        self.assertIn("mode8.toml", report["error"]["msg"])
        root = self._project()
        report, images = self.call("mode8_project_info", {"project_root": str(root)})
        self.assertEqual(images, [])
        self.assertEqual(report["config"]["name"], "demo")
        self.assertEqual(report["asset_count"], 0)

    def test_project_create_and_get_asset_with_previews(self):
        root = self._project()
        report, images = self.call("mode8_project_create_asset", {
            "project_root": str(root), "name": "hero", "archetype": "humanoid_right", "palette": "nes_crimson_hero",
        })
        self.assertEqual(report["name"], "hero")
        self.assertEqual(report["sidecar"]["archetype"], "humanoid_right")
        self.assertEqual(report["sidecar"]["facing"], "right")
        self.assertTrue(report["has_draft"])
        self.assertTrue(report["lint"]["pass"], report["lint"])
        self.assertTrue(report["can_undo"])
        self.assertEqual(len(images), 2)  # master + draft
        master = self.assert_png(images[0], min_side=128)
        w, h = report["size"]
        self.assertEqual(master.width % w, 0)
        entry = Mode8Project(root).history("hero")[-1]
        self.assertEqual((entry["actor"], entry["op"]), ("agent", "create_asset"))

        report, images = self.call("mode8_project_get_asset", {"project_root": str(root), "asset": "hero"})
        self.assertRegex(report["master_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(report["palette"], "nes_crimson_hero")
        self.assertIn("lint", report)
        self.assertEqual(len(images), 2)
        self.assert_png(images[1])

        blank, images = self.call("mode8_project_create_asset", {
            "project_root": str(root), "name": "bg", "art_type": "scene",
        })
        self.assertEqual(blank["sidecar"]["art_type"], "scene")
        self.assertFalse(blank["has_draft"])
        self.assertEqual(len(images), 1)
        dup, _ = self.call("mode8_project_create_asset", {"project_root": str(root), "name": "hero"}, expect_error=True)
        self.assertEqual(dup["error"]["type"], "AssetExistsError")

        info, _ = self.call("mode8_project_info", {"project_root": str(root)})
        by = {a["name"]: a for a in info["assets"]}
        self.assertEqual(set(by), {"hero", "bg"})
        self.assertEqual(by["bg"]["art_type"], "scene")
        for key in ("size", "palette", "master_sha256", "has_draft", "has_parts", "has_pins", "frame_count",
                    "override_count", "stale", "can_undo", "can_redo"):
            self.assertIn(key, by["hero"])

        missing, _ = self.call("mode8_project_get_asset", {"project_root": str(root), "asset": "nope"},
                               expect_error=True)
        self.assertEqual(missing["error"]["type"], "NotFoundError")

    def test_project_save_master_respects_pins_and_detects_conflicts(self):
        root = self._project()
        self.call("mode8_project_create_asset", {"project_root": str(root), "name": "hero",
                                                 "archetype": "humanoid_right"})
        project = Mode8Project(root)
        master_path = root / "assets" / "hero" / "master.png"
        with Image.open(master_path) as im:
            human = np.array(im.convert("RGBA"))
        # A human paints two pixels in Studio with pinning on.
        human[0, 0] = (10, 20, 30, 255)
        human[1, 1] = (40, 50, 60, 255)
        project.save_master("hero", Image.fromarray(human, "RGBA"), actor="human", op="studio_edit", update_pins=True)
        got, _ = self.call("mode8_project_get_asset", {"project_root": str(root), "asset": "hero"})
        self.assertTrue(got["has_pins"])
        sha = got["master_sha256"]

        # The agent regenerates the whole sprite (solid fill) but keeps the human's pinned pixels.
        new = np.zeros_like(human)
        new[2:, 2:] = (200, 30, 30, 255)
        img = self._save_png(Image.fromarray(new, "RGBA"), "agent.png")
        report, images = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": img, "expected_sha256": sha,
        })
        self.assertEqual(report["previous_sha256"], sha)
        self.assertNotEqual(report["sha256"], sha)
        self.assertEqual(report["pinned_pixels"], 2)
        self.assertEqual(report["pinned_preserved"], 2)
        self.assertIn("lint", report)
        self.assertEqual(len(images), 1)
        self.assert_png(images[0])
        with Image.open(master_path) as im:
            saved = np.array(im.convert("RGBA"))
        self.assertEqual(tuple(saved[0, 0]), (10, 20, 30, 255))
        self.assertEqual(tuple(saved[1, 1]), (40, 50, 60, 255))
        self.assertEqual(tuple(saved[5, 5]), (200, 30, 30, 255))
        entry = project.history("hero")[-1]
        self.assertEqual((entry["actor"], entry["op"]), ("agent", "agent_edit"))

        # respect_pins=False overwrites everything.
        raw, _ = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": img, "respect_pins": False, "op": "agent_raw",
        })
        self.assertEqual(raw["pinned_preserved"], 0)
        with Image.open(master_path) as im:
            self.assertEqual(tuple(np.array(im.convert("RGBA"))[0, 0]), (0, 0, 0, 0))

        # Stale expected_sha256: a human edited master.png meanwhile -> ConflictError, nothing written.
        stale = raw["sha256"]
        human2 = new.copy()
        human2[3, 3] = (1, 2, 3, 255)
        project.save_master("hero", Image.fromarray(human2, "RGBA"), actor="human", op="studio_edit")
        current = project.get_asset("hero")["master_sha256"]
        conflict, images = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": img, "expected_sha256": stale,
        }, expect_error=True)
        self.assertEqual(images, [])
        self.assertEqual(conflict["error"]["type"], "ConflictError")
        self.assertEqual(conflict["error"]["expected_sha256"], stale)
        self.assertEqual(conflict["error"]["actual_sha256"], current)
        self.assertEqual(conflict["error"]["path"], "assets/hero/master.png")
        self.assertEqual(project.get_asset("hero")["master_sha256"], current)

    def test_project_save_master_rejects_reserved_ops_pin_size_mismatch_and_clamps(self):
        root = self._project()
        self.call("mode8_project_create_asset", {"project_root": str(root), "name": "hero",
                                                 "archetype": "humanoid_right"})
        project = Mode8Project(root)
        master_path = root / "assets" / "hero" / "master.png"
        with Image.open(master_path) as im:
            human = np.array(im.convert("RGBA"))
        img = self._save_png(Image.fromarray(human, "RGBA"), "same.png")
        before = len(project.history("hero"))
        for bad_op in ("undo", "redo", "../x", "has space", "-lead", "x" * 65, "new\nline"):
            with self.subTest(op=bad_op):
                err, _ = self.call("mode8_project_save_master", {
                    "project_root": str(root), "asset": "hero", "image_path": img, "op": bad_op,
                }, expect_error=True)
                self.assertEqual(err["error"]["type"], "InputError")
        self.assertEqual(len(project.history("hero")), before)  # nothing journaled
        # Empty expected_sha256 means "no concurrency check", not a hash mismatch.
        ok, _ = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": img, "expected_sha256": "", "op": "agent.v2",
        })
        self.assertEqual(ok["op"], "agent.v2")
        # Pins exist at the master size: a differently sized image must not silently drop them.
        human[0, 0] = (10, 20, 30, 255)
        project.save_master("hero", Image.fromarray(human, "RGBA"), actor="human", op="studio_edit", update_pins=True)
        h, w = human.shape[:2]
        big = self._save_png(Image.new("RGBA", (w + 4, h + 4), (200, 30, 30, 255)), "big.png")
        sha = project.get_asset("hero")["master_sha256"]
        err, _ = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": big,
        }, expect_error=True)
        self.assertEqual(err["error"]["type"], "InputError")
        self.assertIn("respect_pins", err["error"]["msg"])
        self.assertEqual(project.get_asset("hero")["master_sha256"], sha)
        resized, _ = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": big, "respect_pins": False,
        })
        self.assertNotEqual(resized["sha256"], sha)
        # History limit must be within 1..500 (the input schema's range; an InputError naming `limit` otherwise).
        for bad in (0, 10**9):
            err, _ = self.call("mode8_project_history", {"project_root": str(root), "asset": "hero", "limit": bad},
                               expect_error=True)
            self.assertEqual((err["error"]["type"], err["error"]["param"]), ("InputError", "limit"))
        hist, _ = self.call("mode8_project_history", {"project_root": str(root), "asset": "hero", "limit": 500})
        self.assertEqual(hist["count"], len(project.history("hero")))
        # Undo/redo still journal their reserved op names internally.
        project.undo("hero", actor="human")
        self.assertEqual(project.history("hero")[-1]["op"], "undo")
        project.redo("hero", actor="human")
        self.assertEqual(project.history("hero")[-1]["op"], "redo")

    def test_fx_and_recolor_schemas_match_implementation(self):
        from mode8.fx import FX_KINDS

        specs = mcp_server._tool_specs()
        fx_spec = specs["mode8_fx"]
        self.assertNotIn("spark,dust", json.dumps({k: v for k, v in fx_spec.items() if k != "fn"}))
        kinds = fx_spec["schema"]["properties"]["kinds"]
        arr = next(a for a in kinds["anyOf"] if a.get("type") == "array")
        self.assertEqual(arr["items"]["enum"], list(FX_KINDS))
        self.assertEqual(fx_spec["schema"]["properties"]["frame_count"]["maximum"], 64)
        rc = specs["mode8_recolor"]
        self.assertNotIn("glob", rc["schema"]["properties"]["inputs"]["description"].lower())
        self.assertIn("ramp", rc["description"])
        self.assertIn("suffix", rc["schema"]["properties"]["name"]["description"])
        for bad in ({"frame_count": 65}, {"size": "513x16", "kinds": "impact"}, {"prefix": "../evil"}):
            args = {"kinds": "sparkle", "out_dir": str(self.dir / "fxbad"), **bad}
            err, _ = self.call("mode8_fx", args, expect_error=True)
            self.assertEqual(err["error"]["type"], "InputError", bad)
        self.assertFalse((self.dir / "evil_sparkle_00.png").exists())

    def test_project_override_history_undo_redo(self):
        root = self._project()
        self.call("mode8_project_create_asset", {"project_root": str(root), "name": "hero",
                                                 "archetype": "humanoid_right"})
        project = Mode8Project(root)
        with Image.open(root / "assets" / "hero" / "master.png") as im:
            master = im.convert("RGBA")
        project.record_frames_generated("hero", {"idle": master, "walk_0": master.copy()}, rig_name="humanoid")

        edited = np.array(master)
        edited[0, 0] = (255, 255, 255, 255)
        edited[0, 1] = (255, 255, 255, 255)
        img = self._save_png(Image.fromarray(edited, "RGBA"), "frame_edit.png")
        report, images = self.call("mode8_project_save_override", {
            "project_root": str(root), "asset": "hero", "frame": "walk_0", "image_path": img,
        })
        self.assertEqual(report["override_stats"], {"pixels": 2, "paint_pixels": 2, "erase_pixels": 0})
        self.assertRegex(report["frame_sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(report["can_undo"])
        self.assertEqual(len(images), 1)
        self.assert_png(images[0])
        self.assertTrue((root / "assets" / "hero" / "overrides" / "walk_0.png").is_file())
        bad = self._save_png(Image.new("RGBA", (3, 3)), "tiny.png")
        err, _ = self.call("mode8_project_save_override", {
            "project_root": str(root), "asset": "hero", "frame": "walk_0", "image_path": bad,
        }, expect_error=True)
        self.assertIn("rig frame", err["error"]["msg"])
        err, _ = self.call("mode8_project_save_override", {
            "project_root": str(root), "asset": "hero", "frame": "nope", "image_path": img,
        }, expect_error=True)
        self.assertEqual(err["error"]["type"], "NotFoundError")

        # Agent master edit, then undo/redo round-trip.
        before = project.get_asset("hero")["master_sha256"]
        new = np.array(master)
        new[5, 5] = (0, 255, 0, 255)
        saved, _ = self.call("mode8_project_save_master", {
            "project_root": str(root), "asset": "hero", "image_path": self._save_png(Image.fromarray(new), "m2.png"),
            "expected_sha256": before,
        })
        after = saved["sha256"]

        hist, images = self.call("mode8_project_history", {"project_root": str(root), "asset": "hero"})
        self.assertEqual(images, [])
        self.assertEqual([e["op"] for e in hist["entries"]], ["create_asset", "save_override", "agent_edit"])
        self.assertTrue(all(e["actor"] == "agent" for e in hist["entries"]))
        self.assertEqual(hist["entries"][-1]["after_sha256"], after)
        self.assertIn("assets/hero/master.png", hist["entries"][-1]["files"])
        self.assertTrue(hist["can_undo"])
        self.assertFalse(hist["can_redo"])
        short, _ = self.call("mode8_project_history", {"project_root": str(root), "asset": "hero", "limit": 1})
        self.assertEqual(short["count"], 1)

        undo, images = self.call("mode8_project_undo", {"project_root": str(root), "asset": "hero"})
        self.assertEqual(undo["sha256"], before)
        self.assertEqual(undo["summary"]["master_sha256"], before)
        self.assertEqual(undo["op"], "agent_edit")
        self.assertTrue(undo["can_redo"])
        self.assertEqual(len(images), 1)
        self.assert_png(images[0])
        redo, images = self.call("mode8_project_redo", {"project_root": str(root), "asset": "hero"})
        self.assertEqual(redo["sha256"], after)
        self.assertEqual(redo["summary"]["master_sha256"], after)
        self.assertFalse(redo["can_redo"])
        self.assert_png(images[0])
        nothing, _ = self.call("mode8_project_redo", {"project_root": str(root), "asset": "hero"}, expect_error=True)
        self.assertEqual(nothing["error"]["type"], "NothingToRedoError")
        entries = project.history("hero")
        self.assertEqual([(e["actor"], e["op"]) for e in entries[-2:]], [("agent", "undo"), ("agent", "redo")])

        # Undo everything back past create_asset: the asset disappears cleanly.
        for _ in range(3):
            undo, _ = self.call("mode8_project_undo", {"project_root": str(root), "asset": "hero"})
        self.assertFalse(undo["exists"])
        self.assertIsNone(undo["summary"])
        back, images = self.call("mode8_project_redo", {"project_root": str(root), "asset": "hero"})
        self.assertTrue(back["exists"])
        self.assertEqual(len(images), 1)

    # -- full protocol round-trip -------------------------------------------------------------

    # -- v0.7: import / maps / extended export ------------------------------------------------

    def _sheet(self, n: int = 4, size: int = 16) -> Path:
        sheet = Image.new("RGBA", (n * size, size), (0, 0, 0, 0))
        cols = [(200, 40, 40), (40, 160, 60), (60, 80, 220), (230, 200, 60)]
        for i in range(n):
            for y in range(3, size - 3):
                for x in range(3 + i % 2, size - 3):
                    sheet.putpixel((i * size + x, y), (*cols[i % 4], 255))
        path = self.dir / "sheet.png"
        sheet.save(path)
        return path

    def test_import_creates_project_asset_with_previews(self):
        root = self.dir / "proj"
        report, images = self.call("mode8_import", {
            "source": str(self._sheet()), "project_root": str(root), "name": "slime",
            "frame_names": "idle,hop_0,hop_1,hop_2", "fps": 10, "art_type": "sprite",
        })
        self.assertEqual(report["tool"], "mode8_import")
        self.assertEqual((report["asset"], report["source_type"], report["frame_count"]), ("slime", "spritesheet", 4))
        self.assertEqual((report["palette"], report["palette_created"], report["master_frame"]), ("slime", True, "idle"))
        self.assertEqual(report["animations"]["hop"]["fps"], 10)
        self.assertTrue((root / "mode8.toml").is_file())
        self.assertTrue((root / "palettes" / "slime.gpl").is_file())
        self.assertEqual(len(images), 2)  # master + frame strip
        master = self.assert_png(images[0], min_side=64)
        self.assertEqual(master.width, master.height)
        strip = self.assert_png(images[1])
        self.assertGreater(strip.width, strip.height)
        project = Mode8Project(root)
        self.assertEqual(project.history("slime")[0]["actor"], "agent")
        self.assertEqual(project.get_asset("slime")["frames"], ["hop_0", "hop_1", "hop_2", "idle"])
        # the imported asset is visible to the co-editing tools
        info, _ = self.call("mode8_project_get_asset", {"project_root": str(root), "asset": "slime"})
        self.assertEqual(info["palette"], "slime")
        # explicit grid + keep_empty + existing palette; errors stay structured
        report, images = self.call("mode8_import", {
            "source": str(self._sheet()), "project_root": str(root), "name": "slime2", "cols": 2, "rows": 1,
            "cell_size": None, "keep_empty": True, "palette": "nes_crimson_hero",
        })
        self.assertEqual((report["frame_count"], report["palette"], report["sheet"]["cell_size"]),
                         (2, "nes_crimson_hero", [32, 16]))
        self.assertEqual(len(images), 2)
        report, _ = self.call("mode8_import", {"source": str(self._sheet()), "project_root": str(root), "name": "slime"},
                              expect_error=True)
        self.assertEqual(report["error"]["type"], "AssetExistsError")
        report, _ = self.call("mode8_import", {"source": str(self._sheet()), "project_root": str(root), "name": "x",
                                               "cell_size": "64x64"}, expect_error=True)
        self.assertEqual(report["error"]["type"], "InputError")

    def test_import_single_frame_has_master_preview_only(self):
        one = self.dir / "one.png"
        Image.new("RGBA", (12, 12), (10, 200, 30, 255)).save(one)
        report, images = self.call("mode8_import", {"source": str(one), "project_root": str(self.dir / "p"), "name": "gem"})
        self.assertFalse(report["frames_recorded"])
        self.assertEqual(len(images), 1)

    def test_maps_writes_normal_and_emission_with_preview(self):
        sprite = self._draft()
        out = self.dir / "maps"
        report, images = self.call("mode8_maps", {"inputs": str(sprite), "out_dir": str(out), "bevel": 1.5,
                                                  "levels": 4, "emissive": "auto"})
        self.assertEqual(report["tool"], "mode8_maps")
        self.assertTrue(report["files"])
        self.assertTrue(all(Path(f).is_file() for f in report["files"]))
        self.assertEqual(len(images), 1)
        self.assert_png(images[0])
        report, _ = self.call("mode8_maps", {"inputs": [str(sprite)], "out_dir": str(out), "bevel": 0},
                              expect_error=True)
        self.assertEqual(report["error"]["type"], "InputError")

    def test_maps_forwards_arguments(self):
        calls = {}

        def fake(inputs, out_dir, parts=None, bevel="auto", strength=2.0, levels=8, emissive="auto", name=None,
                 relief=2.0):
            calls.update(inputs=inputs, out_dir=out_dir, parts=parts, bevel=bevel, strength=strength,
                         levels=levels, emissive=emissive, name=name, relief=relief)
            return {"files": []}

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for f in ("a.png", "b.png", "p.png"):  # input paths are checked (NotFoundError) before the tool runs
            Image.new("RGBA", (2, 2)).save(Path(tmp.name) / f)
        with mock.patch("mode8.maps.generate_lighting_maps", fake), contextlib.chdir(tmp.name):
            report, images = self.call("mode8_maps", {"inputs": ["a.png", "b.png"], "out_dir": "o", "parts": "p.png",
                                                      "strength": 3, "emissive": ["#ff0000", "#00ff00"], "name": "x"})
        self.assertEqual(images, [])
        # bevel defaults to "auto" (sized from the sprite) and relief to 2.0 (T5 interior relief)
        self.assertEqual(calls, {"inputs": ["a.png", "b.png"], "out_dir": "o", "parts": "p.png", "bevel": "auto",
                                 "strength": 3.0, "levels": 8, "emissive": ["#ff0000", "#00ff00"], "name": "x",
                                 "relief": 2.0})
        with mock.patch("mode8.maps.generate_lighting_maps", fake), contextlib.chdir(tmp.name):
            self.call("mode8_maps", {"inputs": "a.png", "out_dir": "o", "bevel": 3, "relief": 0})
        self.assertEqual((calls["bevel"], calls["relief"]), (3.0, 0.0))
        with contextlib.chdir(tmp.name):
            report, _ = self.call("mode8_maps", {"inputs": "a.png", "out_dir": "o", "bevel": "round"},
                                  expect_error=True)
        self.assertEqual(report["error"].get("param"), "bevel")

    def test_export_scene_and_lighting_formats(self):
        master = self._draft()
        frames_dir = self.dir / "frames"
        self.call("mode8_anim", {"master": str(master), "out_dir": str(frames_dir), "rig": "humanoid", "prefix": "hero"})
        out_dir = self.dir / "export"
        report, images = self.call("mode8_export", {
            "inputs": str(frames_dir), "out_dir": str(out_dir), "name": "hero",
            "formats": "atlas,godot_scene,normal,emission", "bevel": 1.0, "levels": 6, "emissive": "auto",
        })
        self.assertTrue((out_dir / "hero.tscn").is_file())
        self.assertTrue((out_dir / "hero.tres").is_file())
        self.assertIn("boxes", json.loads((out_dir / "hero_atlas.json").read_text(encoding="utf-8")))
        self.assertTrue(any(f.endswith(".gdshader") for f in report["files"]))
        self.assertEqual(report["maps"]["levels"], 6)
        self.assert_png(images[0])
        schema = mcp_server._tool_specs()["mode8_export"]["schema"]["properties"]
        for key in ("parts", "bevel", "levels", "emissive"):
            self.assertIn(key, schema)
        self.assertIn("godot_scene", schema["formats"]["description"])

    def test_export_forwards_master_facing_and_strength(self):
        calls = {}

        def fake(src, out_dir, **kw):
            calls.update(src=src, out_dir=out_dir, **kw)
            return {"files": []}

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for f in ("master.png", "p.png"):  # input paths are checked (NotFoundError) before the tool runs
            Image.new("RGBA", (2, 2)).save(Path(tmp.name) / f)
        with mock.patch("mode8.export.export_sprites", fake), contextlib.chdir(tmp.name):
            report, images = self.call("mode8_export", {
                "inputs": "frames", "out_dir": "o", "name": "hero", "formats": "godot_scene,normal",
                "master": "master.png", "facing": "left", "strength": 3.5, "parts": "p.png",
            })
        self.assertEqual(images, [])
        self.assertEqual((calls["master"], calls["facing"], calls["strength"]), ("master.png", "left", 3.5))
        self.assertIsInstance(calls["strength"], float)
        self.assertEqual((calls["parts"], calls["formats"]), ("p.png", ["godot_scene", "normal"]))
        with mock.patch("mode8.export.export_sprites", fake):
            calls.clear()
            self.call("mode8_export", {"inputs": "frames", "out_dir": "o"})
        self.assertEqual((calls["master"], calls["facing"], calls["strength"]), (None, None, 2.0))
        with mock.patch("mode8.export.export_sprites", side_effect=AssertionError("called")) as spy:
            report, _, is_error = mcp_server.call_tool_sync(
                "mode8_export", {"inputs": "frames", "out_dir": "o", "facing": "up"})
        self.assertTrue(is_error, report)
        spy.assert_not_called()
        props = mcp_server._tool_specs()["mode8_export"]["schema"]["properties"]
        self.assertEqual(props["strength"]["default"], 2.0)
        self.assertEqual(props["facing"]["enum"], ["left", "right", None])
        self.assertIn("master", props)
        params = inspect.signature(mcp_server.tool_export).parameters
        self.assertEqual(tuple(params[k].default for k in ("master", "facing", "strength")), (None, None, 2.0))

    def test_export_master_and_facing_reach_the_scene(self):
        master = self._draft()
        frames_dir = self.dir / "frames2"
        self.call("mode8_anim", {"master": str(master), "out_dir": str(frames_dir), "rig": "humanoid", "prefix": "hero"})
        import mode8.boxes as boxes

        with mock.patch.object(boxes, "export_godot_scene", wraps=boxes.export_godot_scene) as spy:
            report, _ = self.call("mode8_export", {
                "inputs": str(frames_dir), "out_dir": str(self.dir / "exp2"), "name": "hero",
                "formats": "godot_scene", "master": str(master), "facing": "right",
            })
        kw = spy.call_args.kwargs
        self.assertEqual(kw["facing"], "right")
        with Image.open(master) as m:
            self.assertEqual(kw["master"].size, m.size)
        self.assertTrue(report["godot_scene"]["tscn"].endswith("hero.tscn"))

    def test_in_memory_client_round_trip(self):
        try:
            from mcp import Client
        except ImportError:  # pragma: no cover - older SDKs
            self.skipTest("mcp.Client not available")

        out = self.dir / "rt.png"

        async def main():
            async with Client(self.server) as client:
                tools = await client.list_tools()
                res = await client.call_tool("mode8_draft", {"archetype": "knight_right", "out": str(out)})
                pals = await client.read_resource("mode8://palettes")
                return tools, res, pals

        tools, res, pals = _run(main())
        self.assertEqual({t.name for t in tools.tools}, EXPECTED_TOOLS)
        self.assertFalse(res.is_error)
        self.assertEqual(json.loads(res.content[0].text)["archetype"], "knight_right")
        self.assert_png(res.content[1])
        self.assertTrue(json.loads(pals.contents[0].text))


class MissingSdkTest(unittest.TestCase):
    def test_run_server_raises_install_hint_when_sdk_missing(self):
        saved = mcp_server.HAS_MCP
        mcp_server.HAS_MCP = False
        try:
            with self.assertRaises(RuntimeError) as cm:
                mcp_server.run_mcp_server()
            self.assertIn('pip install "mode8[mcp]"', str(cm.exception))
            with self.assertRaises(RuntimeError):
                mcp_server.create_server()
        finally:
            mcp_server.HAS_MCP = saved


if __name__ == "__main__":
    unittest.main()
