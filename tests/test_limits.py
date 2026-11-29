"""The documented caps of mode8.limits: every surface refuses an absurd size / count with an InputError
that names the parameter (CLI exit 2, MCP error.type "InputError", Studio 400) -- never a MemoryError."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from mode8 import cli, limits, mcp_server
from mode8.errors import InputError
from mode8.export import export_sprites, pack_atlas
from mode8.schema import build_schema

try:
    from starlette.testclient import TestClient

    from mode8.studio import create_app

    HAS_STUDIO = True
except ImportError:  # pragma: no cover - optional extra
    HAS_STUDIO = False

HUGE = "99999x99999"


def run_cli(*argv: str) -> tuple[int, dict]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = int(exc.code or 0)
    text = out.getvalue().strip()
    return code, (json.loads(text.splitlines()[-1]) if text else {})


def _png(path: Path, size=(8, 8)) -> str:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(1, size[0] - 1):
        for y in range(1, size[1] - 1):
            im.putpixel((x, y), (200, 40, 40, 255))
    im.save(path)
    return str(path)


class LimitsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.png = _png(self.dir / "s.png")

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestCliLimits(LimitsTestCase):
    def assert_limit(self, param: str, *argv: str) -> None:
        code, doc = run_cli(*argv)
        self.assertEqual(code, 2, f"mode8 {' '.join(argv)} -> {code}: {doc}")
        self.assertIs(doc["ok"], False)
        self.assertEqual(doc["error"]["type"], "InputError", doc)
        self.assertEqual(doc["error"].get("param"), param, doc)

    def test_absurd_values_are_input_errors(self) -> None:
        d = str(self.dir)
        cases = [
            ("size", "draft", "humanoid_right", "--out", f"{d}/d.png", "--size", HUGE),
            ("size", "tile", "brick", "--out", f"{d}/t.png", "--size", HUGE),
            ("size", "pixelize", self.png, "--out", f"{d}/p.png", "--size", HUGE),
            ("size", "ui", "--kinds", "panel", "--out-dir", f"{d}/ui", "--size", HUGE),
            ("size", "fx", "--kinds", "explosion", "--out-dir", f"{d}/fx", "--size", HUGE),
            ("frame_count", "fx", "--kinds", "explosion", "--out-dir", f"{d}/fx", "--frame-count", "100000"),
            ("default_size", "init", f"{d}/proj", "--default-size", HUGE),
            ("gif_scale", "export", self.png, "--out-dir", f"{d}/e", "--gif-scale", "100000"),
            ("padding", "export", self.png, "--out-dir", f"{d}/e", "--padding", "100000"),
            ("fps", "export", self.png, "--out-dir", f"{d}/e", "--fps", "100000"),
            ("scale", "font", "--out-dir", f"{d}/f", "--scale", "100000"),
        ]
        for param, *argv in cases:
            with self.subTest(argv=argv):
                self.assert_limit(param, *argv)
        self.assertFalse((self.dir / "proj").exists())
        self.assertFalse((self.dir / "e").exists())

    def test_the_limits_themselves_are_accepted(self) -> None:
        side = f"{limits.MAX_CANVAS_SIDE}x8"
        code, doc = run_cli("tile", "brick", "--out", str(self.dir / "t.png"), "--size", side)
        self.assertEqual(code, 0, doc)
        self.assertEqual(doc["size"], [limits.MAX_CANVAS_SIDE, 8])
        code, doc = run_cli("export", self.png, "--out-dir", str(self.dir / "e"), "--gif-scale",
                            str(limits.MAX_SCALE), "--padding", str(limits.MAX_PADDING), "--fps", str(limits.MAX_FPS))
        self.assertEqual(code, 0, doc)


class TestPythonLimits(LimitsTestCase):
    def test_export_caps(self) -> None:
        with self.assertRaises(InputError) as cm:
            export_sprites(self.png, str(self.dir / "e"), gif_scale=100000)
        self.assertEqual(cm.exception.extra["param"], "gif_scale")
        with self.assertRaises(InputError) as cm:
            export_sprites(self.png, str(self.dir / "e"), padding=100000)
        self.assertEqual(cm.exception.extra["param"], "padding")
        self.assertFalse((self.dir / "e").exists())

    def test_gif_side_cap(self) -> None:
        big = _png(self.dir / "big.png", (limits.MAX_GIF_SIDE // 4 + 1, 4))
        with self.assertRaises(InputError) as cm:
            export_sprites(big, str(self.dir / "e"), gif_scale=4)
        self.assertEqual(cm.exception.extra["param"], "gif_scale")
        self.assertFalse((self.dir / "e").exists())

    def test_atlas_side_and_frame_caps(self) -> None:
        wide = Image.new("RGBA", (limits.MAX_ATLAS_SIDE, 1))
        with self.assertRaises(InputError) as cm:
            pack_atlas({"a": wide}, padding=1)
        self.assertEqual(cm.exception.extra["param"], "atlas_size")
        frames = {f"f{i}": Image.new("RGBA", (1, 1)) for i in range(limits.MAX_FRAMES + 1)}
        with self.assertRaises(InputError):
            pack_atlas(frames)

    def test_check_helpers(self) -> None:
        self.assertEqual(limits.check_size([3, 4]), (3, 4))
        self.assertIsNone(limits.check_size(None))
        for bad in ((0, 4), (limits.MAX_CANVAS_SIDE + 1, 1), ("3", 4), (True, 4), 5, (1, 2, 3)):
            with self.subTest(bad=bad), self.assertRaises(InputError) as cm:
                limits.check_size(bad, "size")
            self.assertEqual(cm.exception.extra["param"], "size")
        self.assertEqual(limits.check_int(2.0, "n", 1, 3), 2)
        with self.assertRaises(InputError):
            limits.check_int(4, "n", 1, 3)


class TestMcpLimits(LimitsTestCase):
    def assert_limit(self, tool: str, args: dict, param: str) -> None:
        report, _, is_error = mcp_server.call_tool_sync(tool, args)
        self.assertTrue(is_error, report)
        self.assertEqual(report["error"]["type"], "InputError", report)
        self.assertEqual(report["error"].get("param"), param, report)

    def test_absurd_values_are_input_errors(self) -> None:
        d = str(self.dir)
        self.assert_limit("mode8_draft", {"archetype": "humanoid_right", "out": f"{d}/d.png", "size": HUGE}, "size")
        self.assert_limit("mode8_tile", {"kind": "brick", "out": f"{d}/t.png", "size": [99999, 99999]}, "size")
        self.assert_limit("mode8_pixelize", {"source": self.png, "out": f"{d}/p.png", "size": HUGE}, "size")
        self.assert_limit("mode8_export", {"inputs": self.png, "out_dir": f"{d}/e", "gif_scale": 100000}, "gif_scale")
        self.assert_limit("mode8_export", {"inputs": self.png, "out_dir": f"{d}/e", "fps": 100000}, "fps")
        from mode8.project import init_project

        init_project(f"{d}/proj")
        self.assert_limit("mode8_project_create_asset", {"project_root": f"{d}/proj", "name": "hero",
                                                         "size": HUGE}, "size")


@unittest.skipUnless(HAS_STUDIO, "needs the studio extra (starlette)")
class TestStudioLimits(unittest.TestCase):
    TOKEN = "limits-token-0123456789"

    def setUp(self) -> None:
        from mode8.project import init_project

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="limits")
        self.app = create_app(self.root, allowed_hosts=["testserver"], token=self.TOKEN, enable_watcher=False)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.h = {"X-Mode8-Token": self.TOKEN}
        self.assertEqual(self.client.post("/api/assets", headers=self.h, json={"name": "hero"}).status_code, 201)

    def tearDown(self) -> None:
        self.app.state.studio.jobs.shutdown(wait=True)
        self.client.close()
        self._tmp.cleanup()

    def assert_limit(self, path: str, body: dict, param: str) -> None:
        r = self.client.post(path, headers=self.h, json=body)
        self.assertEqual(r.status_code, 400, r.text)
        err = r.json()["error"]
        self.assertEqual(err["type"], "InputError", err)
        self.assertEqual(err.get("param"), param, err)

    def test_absurd_values_are_400(self) -> None:
        self.assert_limit("/api/assets", {"name": "big", "size": [99999, 99999]}, "size")
        self.assert_limit("/api/assets/hero/draft", {"archetype": "humanoid_right", "size": HUGE}, "size")
        self.assert_limit("/api/assets/hero/export", {"gif_scale": 100000}, "gif_scale")
        self.assert_limit("/api/assets/hero/export", {"fps": 100000}, "fps")
        self.assert_limit("/api/jobs/gen", {"asset": "hero", "prompt": "x", "n": 100000}, "n")


class TestSchemaLimits(unittest.TestCase):
    def test_schema_lists_every_limit(self) -> None:
        section = build_schema(["limits"])["limits"]
        self.assertEqual({k: v["value"] for k, v in section["values"].items()},
                         {k: v for k, (v, _) in limits.LIMITS.items()})
        self.assertEqual(section["values"]["max_canvas_side"]["value"], limits.MAX_CANVAS_SIDE)
        for name, value in vars(limits).items():
            if name.startswith("MAX_"):
                with self.subTest(name=name):
                    self.assertIn(name.lower(), limits.LIMITS)
                    self.assertEqual(limits.LIMITS[name.lower()][0], value)

    def test_surfaces_share_the_constants(self) -> None:
        from mode8 import fx, importer, project
        from mode8.font import MAX_EXPORT_SCALE

        self.assertEqual(fx.FX_MAX_SIDE, limits.MAX_FX_SIDE)
        self.assertEqual(fx.FX_MAX_FRAMES, limits.MAX_FX_FRAMES)
        self.assertEqual(importer.MAX_FRAMES, limits.MAX_FRAMES)
        self.assertEqual(importer.MAX_SHEET_SIDE, limits.MAX_ATLAS_SIDE)
        self.assertEqual(project.MAX_LAYERS, limits.MAX_LAYERS)
        self.assertEqual(MAX_EXPORT_SCALE, limits.MAX_SCALE)
        self.assertEqual(mcp_server.UI_MAX_SIDE, limits.MAX_CANVAS_SIDE)
        specs = mcp_server._tool_specs()
        self.assertEqual(specs["mode8_export"]["schema"]["properties"]["gif_scale"]["maximum"], limits.MAX_SCALE)
        self.assertEqual(specs["mode8_gen"]["schema"]["properties"]["n"]["maximum"], limits.MAX_CANDIDATES)
        if HAS_STUDIO:
            from mode8.studio import app as studio_app

            self.assertEqual(studio_app.MAX_BODY_BYTES, limits.MAX_BODY_BYTES)
            self.assertEqual(studio_app.MAX_IMAGE_BODY_BYTES, limits.MAX_IMAGE_BODY_BYTES)


if __name__ == "__main__":
    unittest.main()
