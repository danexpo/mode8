"""Offline tests for the Mode 8 stdio MCP server (`mode8.mcp_server`).

Tools and resources are exercised directly through the server's registered MCP handlers, plus one
full in-memory client <-> server round-trip. No GPU, ComfyUI, or network access is required.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import mcp_server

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
    "mode8_anim",
    "mode8_tile",
    "mode8_export",
    "mode8_lint",
    "mode8_pixelize",
    "mode8_doctor",
    "mode8_verify",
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
        pals = json.loads(mcp_server.read_resource_json("mode8://palettes"))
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
        self.assertEqual(report["error"]["type"], "ValueError")


@unittest.skipUnless(HAS_MCP, "mcp SDK not installed")
class McpServerTest(unittest.TestCase):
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
        self.assertEqual(props["art_type"]["enum"],
                         ["sprite", "portrait", "isometric", "topdown", "scene", "icon", "tile", None])
        self.assertIn("oklab", props["metric"]["enum"])
        self.assertIn("bayer4", props["dither"]["enum"])
        self.assertEqual(set(props["bg"]["enum"]), {"none", "corners", "opaque", None})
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
        pals = self.read("mode8://palettes")
        self.assertIsInstance(pals, list)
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
        self.assertTrue(set(Path(f).stem.split("_", 1)[1] for f in report["frames"]) <= {"idle", "walk_0", "walk_1", "walk_2", "walk_3"})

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
            {"src": str(src), "out": str(out), "size": [16, 16], "palette": "nes_crimson_hero", "bg": "corners"},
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
        self.assertEqual(report["error"]["type"], "ValueError")

    def test_doctor_unreachable_port(self):
        url = f"http://127.0.0.1:{_free_port()}"
        report, images = self.call("mode8_doctor", {"comfy_url": url, "preset": "kleinedit"})
        self.assertEqual(images, [])
        self.assertFalse(report["reachable"])
        self.assertFalse(report["ready"])
        self.assertEqual(report["comfy_url"], url)
        self.assertIn("error", report)
        self.assertTrue(report["hints"])

    def test_gen_errors_cleanly_without_draft(self):
        report, images = self.call(
            "mode8_gen",
            {"prompt": "a knight", "out": str(self.dir / "g.png"), "palette": HERO_PAL, "preset": "kleinedit"},
            expect_error=True,
        )
        self.assertEqual(images, [])
        self.assertEqual(report["tool"], "mode8_gen")

    def test_gen_requires_palette_or_colors(self):
        report, images = self.call("mode8_gen", {"prompt": "a tile", "out": str(self.dir / "t.png"),
                                                 "art_type": "tile"}, expect_error=True)
        self.assertEqual(images, [])
        self.assertIn("colors", report["error"]["msg"])

    def test_gen_forwards_new_options(self):
        from mode8 import gen

        out = self.dir / "scene.png"
        Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(out)
        fake = {"out": str(out), "lint_pass": True}
        with mock.patch.object(gen, "generate_asset", return_value=fake) as spy:
            report, images = self.call("mode8_gen", {
                "prompt": "harbor at night", "out": str(out), "art_type": "scene", "colors": 12,
                "metric": "oklab", "dither": "bayer4", "tile_x": True, "bg": "opaque", "size": "320x180",
            })
            kw = spy.call_args.kwargs
            self.assertIsNone(kw["palette_path"])
            self.assertEqual((kw["art_type"], kw["colors"], kw["metric"], kw["dither"]), ("scene", 12, "oklab", "bayer4"))
            self.assertEqual((kw["tile_x"], kw["tile_y"], kw["bg"], kw["outline_black"], kw["preset"]),
                             (True, None, "opaque", None, None))
            self.assertEqual(kw["size"], (320, 180))
            self.assertEqual(len(images), 1)

            self.call("mode8_gen", {"prompt": "knight", "out": str(out), "palette": HERO_PAL})
            kw = spy.call_args.kwargs
            self.assertEqual((kw["outline_black"], kw["art_type"], kw["colors"]), (True, None, None))
            self.assertTrue(kw["palette_path"].endswith("nes_crimson_hero.gpl"))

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
        self.assertEqual((report["art_type"], report["preset"], report["size"]), ("icon", "style", [24, 24]))
        self.assertEqual((report["colors"], report["metric"], report["bg"]), (6, "oklab", "corners"))
        self.assertTrue(report["outline_black"])
        self.assertEqual(report["render_size"], [1024, 1024])
        self.assertTrue(out.is_file())
        self.assert_png(images[0])
        graph = next(iter(comfy.prompts.values()))
        self.assertIn("inventory icon", graph["pos"]["inputs"]["text"])

    # -- full protocol round-trip -------------------------------------------------------------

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
