"""Round 2, wave B (B-T9): every wave-A Python API is reachable from the CLI and MCP, with the same names.

Table-driven: each row runs one `mode8 ...` command (in-process, JSON envelope) or one MCP tool call and checks
the report / error shape. Generation is mocked (no ComfyUI); everything else runs for real on tiny inputs.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import cli, mcp_server


def run_cli(*argv, cwd: str | os.PathLike | None = None) -> tuple[int, dict]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        stack.enter_context(mock.patch.dict(os.environ, {"MODE8_FORMAT": "json"}))
        if cwd is not None:
            stack.enter_context(contextlib.chdir(cwd))
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as exc:  # argparse usage errors
            code = int(exc.code or 0)
    text = out.getvalue().strip()
    return code, (json.loads(text.splitlines()[-1]) if text else {})


def call(tool: str, args: dict) -> tuple[dict, bool]:
    report, _previews, is_error = mcp_server.call_tool_sync(tool, args)
    return report, is_error


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"COMFY_URL": "http://127.0.0.1:9"})
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()


class TestRetiredValues(_Tmp):
    """Renamed or removed values are usage errors that name the replacement (CLI) / suggest it (MCP)."""

    def test_cli_table(self) -> None:
        rows = [
            (["gen", "x", "--out", "g.png", "--bg", "corners"], ["transparent"], "--bg transparent"),
            (["gen", "x", "--out", "g.png", "--bg", "opaque"], ["keep"], "--bg keep"),
            (["gen", "x", "--out", "g.png", "--art-type", "tile"], [], "mode8 tile"),
            (["pixelize", "a.png", "--out", "p.png", "--bg", "corners"], ["transparent"], "--bg transparent"),
        ]
        for argv, suggestions, hint in rows:
            with self.subTest(argv=argv):
                code, doc = run_cli(*argv, cwd=self.dir)
                self.assertEqual(code, 2, doc)
                err = doc["error"]
                self.assertEqual(err["type"], "UsageError")
                self.assertEqual(err.get("suggestions", []), suggestions)
                self.assertIn(hint, err["hint"])

    def test_mcp_table(self) -> None:
        rows = [
            ("mode8_gen", {"prompt": "x", "out": "g.png", "bg": "corners"}, "bg", ["transparent"]),
            ("mode8_gen", {"prompt": "x", "out": "g.png", "bg": "opaque"}, "bg", ["keep"]),
            ("mode8_gen", {"prompt": "x", "out": "g.png", "sise": "8x8"}, "sise", ["size", "passes"]),
            ("mode8_pixelize", {"source": "a.png", "out": "p.png", "bg": "corners"}, "bg", ["transparent"]),
            ("mode8_gen", {"prompt": "x", "out": "g.png", "art_type": "tile"}, "art_type", []),
        ]
        for tool, args, param, suggestions in rows:
            with self.subTest(tool=tool, args=args):
                report, is_error = call(tool, args)
                self.assertTrue(is_error, report)
                self.assertEqual((report["error"]["type"], report["error"]["param"]), ("InputError", param))
                self.assertEqual(report["error"].get("suggestions", []), suggestions)


class TestGenerationFlags(_Tmp):
    """Generation is mocked: the flags reach the Python API under the API's names."""

    def test_gen_passes_and_bg_reach_generate_asset(self) -> None:
        draft = self.dir / "d.png"
        Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(draft)
        fake = {"out": str(self.dir / "g.png"), "pass": True}
        for argv, kw in (([], {"passes": None, "bg": None}),
                         (["--passes", "1", "--bg", "fill"], {"passes": 1, "bg": "fill"}),
                         (["--passes", "2", "--bg", "keep"], {"passes": 2, "bg": "keep"})):
            with self.subTest(argv=argv), mock.patch.object(cli, "generate_asset", return_value=dict(fake)) as spy:
                code, doc = run_cli("gen", "knight", "--draft", draft, "--out", self.dir / "g.png", *argv)
                self.assertEqual(code, 0, doc)
                for k, v in kw.items():
                    self.assertEqual(spy.call_args.kwargs[k], v)
        code, doc = run_cli("gen", "knight", "--draft", draft, "--out", self.dir / "g.png", "--passes", "3")
        self.assertEqual((code, doc["error"]["type"]), (2, "UsageError"))

    def test_mcp_gen_and_inpaint_forward_passes(self) -> None:
        from mode8 import gen, inpaint

        fake = {"out": str(self.dir / "g.png"), "pass": True}
        with mock.patch.object(gen, "generate_asset", return_value=dict(fake)) as spy:
            report, is_error = call("mode8_gen", {"prompt": "p", "out": str(self.dir / "g.png"), "art_type": "icon",
                                                  "passes": 2, "bg": "transparent"})
            self.assertFalse(is_error, report)
            self.assertEqual((spy.call_args.kwargs["passes"], spy.call_args.kwargs["bg"]), (2, "transparent"))
        src = self.dir / "m.png"
        Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(src)
        with mock.patch.object(inpaint, "inpaint_region", return_value=dict(fake)) as spy:
            report, is_error = call("mode8_inpaint", {"master": str(src), "mask": str(src), "prompt": "p",
                                                      "palette": "nes_crimson_hero", "out": str(self.dir / "i.png"),
                                                      "passes": 1})
            self.assertFalse(is_error, report)
            self.assertEqual(spy.call_args.kwargs["passes"], 1)

    def test_icons_cli_and_mcp(self) -> None:
        out = self.dir / "icons"
        fake = {"icons": [{"item": "red potion", "out": str(out / "01_red_potion.png"), "pass": True,
                           "failed_rules": [], "seed": 4, "size": [32, 32]}],
                "anchor": str(out / "01_red_potion.png"), "pass": True, "sheet": None, "seed": 4, "warnings": []}
        with mock.patch.object(cli, "generate_icon_set", return_value=dict(fake)) as spy:
            code, doc = run_cli("icons", "red potion", "iron sword", "--out-dir", out, "--n", "3", "--seed", "4",
                                "--size", "24x24", "--keep-candidates")
            self.assertEqual(code, 0, doc)
            self.assertEqual(spy.call_args.args, (["red potion", "iron sword"], str(out)))
            kw = spy.call_args.kwargs
            self.assertEqual((kw["n"], kw["seed"], kw["size"], kw["keep_candidates"]), (3, 4, (24, 24), True))
        from mode8 import gen

        with mock.patch.object(gen, "generate_icon_set", return_value=dict(fake)) as spy:
            report, is_error = call("mode8_icons", {"items": ["red potion"], "out_dir": str(out), "n": 1})
            self.assertFalse(is_error, report)
            self.assertEqual(spy.call_args.args[0], ["red potion"])
        report, is_error = call("mode8_icons", {"items": [], "out_dir": str(out)})
        self.assertTrue(is_error)
        self.assertEqual(report["error"]["param"], "items")


class TestDraftAnimTile(_Tmp):
    def test_draft_pose(self) -> None:
        code, doc = run_cli("draft", "knight_right", "--pose", "walk_0", "--out", self.dir / "w.png")
        self.assertEqual((code, doc["pose"]), (0, "walk_0"))
        code, doc = run_cli("draft", "knight_right", "--pose", "wlak_0", "--out", self.dir / "x.png")
        self.assertEqual((code, doc["error"]["param"]), (2, "pose"))
        self.assertIn("walk_0", doc["error"]["suggestions"])
        report, is_error = call("mode8_draft", {"archetype": "slime", "pose": "hop_2", "out": str(self.dir / "s.png")})
        self.assertFalse(is_error, report)
        self.assertEqual(report["pose"], "hop_2")
        code, doc = run_cli("list", "archetypes")
        self.assertIn("hop_0", doc["poses"]["slime"])

    def test_anim_archetype_and_asset_prefix(self) -> None:
        adir = self.dir / "assets" / "hero"
        adir.mkdir(parents=True)
        run_cli("draft", "knight_right", "--out", adir / "master.png")
        code, doc = run_cli("anim", adir / "master.png", "--rig", "humanoid", "--archetype", "knight_right",
                            "--out-dir", adir / "frames")
        self.assertEqual(code, 0, doc)
        # assets/<name>/master.png -> frames named after the asset, so `export --name hero` gets plain animations
        self.assertTrue(all(Path(f).name.startswith("hero_") for f in doc["frames"]), doc["frames"])
        self.assertEqual(doc["archetype"], "knight_right")
        code, doc = run_cli("export", adir / "frames", "--out-dir", self.dir / "e", "--name", "hero",
                            "--formats", "atlas")
        self.assertEqual(code, 0, doc)
        self.assertIn("walk", doc["animations"])
        report, is_error = call("mode8_anim", {"master": str(adir / "master.png"), "rig": "humanoid",
                                               "archetype": "knight_right", "out_dir": str(self.dir / "m")})
        self.assertFalse(is_error, report)

    def test_tile_outline_and_shadow(self) -> None:
        code, doc = run_cli("tile", "chest", "--outline-black", "--shadow", "--out", self.dir / "c.png")
        self.assertEqual(code, 0, doc)
        self.assertEqual((doc["outline"], doc["outline_color"]), ("black", "#000000"))
        self.assertTrue(Path(doc["shadow"]).is_file())
        for argv, param in ((["tile", "grass", "--shadow", "--out", self.dir / "g.png"], "shadow"),
                            (["tile", "hud_portrait", "--out", self.dir / "h.png"], "source")):
            with self.subTest(argv=argv):
                code, doc = run_cli(*argv)
                self.assertEqual((code, doc["error"]["param"]), (2, param))
        report, is_error = call("mode8_tile", {"kind": "rock", "out": str(self.dir / "r.png"), "shadow": True})
        self.assertFalse(is_error, report)
        self.assertEqual(report["outline"], "dark")

    def test_autotile_transitions(self) -> None:
        code, doc = run_cli("autotile", "grass_water", "--out-dir", self.dir / "shore", "--formats", "godot")
        self.assertEqual(code, 0, doc)
        self.assertEqual(len(doc["terrains"]), 2)
        report, is_error = call("mode8_autotile", {"source": "grass_dirt", "out_dir": str(self.dir / "path")})
        self.assertFalse(is_error, report)


class TestExportUiFontFx(_Tmp):
    def _frames(self) -> Path:
        frames = self.dir / "frames"
        frames.mkdir()
        for i in range(2):
            im = Image.new("RGBA", (12, 16), (0, 0, 0, 0))
            for x in range(2, 10):
                for y in range(2 + i, 14):
                    im.putpixel((x, y), (200, 40, 40, 255))
            im.save(frames / f"walk_{i}.png")
        return frames

    def test_export_extrude_power_of_two_and_box_overrides(self) -> None:
        frames = self._frames()
        boxes = self.dir / "boxes.json"
        boxes.write_text(json.dumps({"schema": "mode8.boxes/1", "frames": {"walk_0": {"hurtbox": {"x": 2, "y": 2,
                                                                                                "w": 8, "h": 12}}}}))
        code, doc = run_cli("export", frames, "--out-dir", self.dir / "e", "--name", "hero", "--formats",
                            "atlas,godot_scene", "--extrude", "2", "--power-of-two", "--box-overrides", boxes)
        self.assertEqual(code, 0, doc)
        self.assertEqual((doc["atlas"]["extrude"], doc["atlas"]["power_of_two"]), (2, True))
        w, h = doc["atlas"]["size"]
        self.assertTrue(w & (w - 1) == 0 and h & (h - 1) == 0, doc["atlas"]["size"])
        code, doc = run_cli("export", frames, "--formats", "atlas")
        self.assertEqual((code, doc["error"]["param"]), (2, "out_dir"))
        report, is_error = call("mode8_export", {"inputs": str(frames), "out_dir": str(self.dir / "m"),
                                                 "formats": "atlas", "extrude": 1})
        self.assertFalse(is_error, report)
        self.assertEqual(report["atlas"]["extrude"], 1)

    def test_export_project_asset(self) -> None:
        frames = self._frames()
        proj = self.dir / "proj"
        self.assertEqual(run_cli("init", proj)[0], 0)
        code, doc = run_cli("import", frames, "--project-root", proj, "--name", "hero", "--art-type", "sprite")
        self.assertEqual(code, 0, doc)
        (proj / "assets" / "hero" / "boxes.json").write_text(json.dumps(
            {"schema": "mode8.boxes/1", "frames": {"walk_0": {"hitbox": None}, "breath": {"hitbox": None}}}))
        code, doc = run_cli("export", "hero", "--formats", "atlas,godot_scene", cwd=proj)
        self.assertEqual(code, 0, doc)
        self.assertEqual(Path(doc["project_export"]["out_dir"]), (proj / "exports" / "hero").resolve())
        self.assertTrue(any("breath" in w for w in doc["warnings"]), doc.get("warnings"))  # orphaned edit: a warning
        code, doc = run_cli("export", "nobody", cwd=proj)
        self.assertEqual((code, doc["error"]["type"], doc["error"]["param"]), (2, "NotFoundError", "asset"))
        report, is_error = call("mode8_export", {"project_root": str(proj), "asset": "hero", "formats": "atlas"})
        self.assertFalse(is_error, report)
        report, is_error = call("mode8_export", {"asset": "hero"})
        self.assertEqual((is_error, report["error"]["param"]), (True, "project_root"))

    def test_ui_studs_and_preview(self) -> None:
        code, doc = run_cli("ui", "--kinds", "dialog_box,button,checkbox", "--out-dir", self.dir / "ui", "--studs",
                            "--preview", self.dir / "mock.png", "--preview-scale", "2")
        self.assertEqual(code, 0, doc)
        self.assertIs(doc["studs"], True)
        self.assertTrue((self.dir / "mock.png").is_file())
        self.assertTrue(all(lb["contrast"] >= 4.5 for lb in doc["preview"]["labels"] if lb.get("enabled", True)))
        for argv, param in ((["--preview-scale", "4"], "preview_scale"),
                            (["--source", self.dir / "mock.png"], "margins")):
            with self.subTest(argv=argv):
                code, doc = run_cli("ui", "--out-dir", self.dir / "u2", *argv)
                self.assertEqual((code, doc["error"]["param"]), (2, param))
        report, is_error = call("mode8_ui", {"out_dir": str(self.dir / "u3"), "kinds": "panel", "studs": True})
        self.assertFalse(is_error, report)

    def test_font_charset_and_kern(self) -> None:
        code, doc = run_cli("font", "--out-dir", self.dir / "f", "--charset", "ascii", "--no-kern")
        self.assertEqual((code, doc["glyph_count"], doc["kerning_pairs"]), (0, 95, 0))
        report, is_error = call("mode8_font", {"out_dir": str(self.dir / "g")})
        self.assertEqual((report["charset"], report["glyph_count"]), ("latin1", 191))

    def test_fx_outline_and_frame_count_default(self) -> None:
        code, doc = run_cli("fx", "--kinds", "sparkle", "--out-dir", self.dir / "fx", "--outline", "black")
        self.assertEqual(code, 0, doc)
        self.assertEqual((doc["outline"], doc["effects"]["sparkle"]["frames"]), ("black", 8))
        self.assertTrue(Path(doc["timing_sidecar"]).is_file())
        report, is_error = call("mode8_fx", {"kinds": "heal", "out_dir": str(self.dir / "f2"), "outline": "none"})
        self.assertFalse(is_error, report)


class TestProjectAndChecks(_Tmp):
    def test_refresh_godot_needs_a_godot_project(self) -> None:
        proj = self.dir / "p"
        run_cli("init", proj)
        code, doc = run_cli("init", proj, "--refresh-godot")
        self.assertEqual((code, doc["error"]["type"]), (2, "NotFoundError"))
        code, doc = run_cli("init", proj, "--assets", "hero")
        self.assertEqual((code, doc["error"]["param"]), (2, "assets"))
        code, doc = run_cli("init", proj, "--refresh-godot", "--template", "platformer")
        self.assertEqual((code, doc["error"]["param"]), (2, "template"))
        report, is_error = call("mode8_project_init", {"project_root": str(proj)})
        self.assertEqual((is_error, report["error"]["param"]), (True, "template"))

    def test_verify_skips_bbox_size_for_deforming_rigs(self) -> None:
        run_cli("draft", "slime", "--out", self.dir / "s.png")
        code, doc = run_cli("anim", self.dir / "s.png", "--rig", "blob", "--out-dir", self.dir / "fr" / "slime")
        self.assertEqual(code, 0, doc)
        code, doc = run_cli("verify", "--assets-dir", self.dir / "fr", "--check-anim")
        self.assertEqual(code, 0, doc)
        anim = doc["animations"]["slime"]
        self.assertEqual((anim["rig"], anim["deforming"]), ("blob", True))
        self.assertTrue(any(c["checks"] == ["bbox_width", "bbox_height"] for c in anim["skipped_checks"]))

    def test_aseprite_round_trips_ticks(self) -> None:
        run_cli("draft", "knight_right", "--out", self.dir / "k.png")
        run_cli("anim", self.dir / "k.png", "--rig", "humanoid", "--frames", "attack", "--out-dir", self.dir / "a")
        code, doc = run_cli("aseprite", "export", self.dir / "a", "--out", self.dir / "a.aseprite")
        self.assertEqual(code, 0, doc)
        self.assertTrue(doc["timing_sidecar"].endswith(".anim.json"))
        code, doc = run_cli("aseprite", "import", self.dir / "a.aseprite", "--out-dir", self.dir / "b")
        self.assertEqual(code, 0, doc)
        # frames keep the master's prefix (k_windup ...), so the tag is k_attack; its 2,1,2 ticks at 8 fps survive
        attack = doc["animations"]["k_attack"]
        self.assertEqual((attack["fps"], attack["durations"]), (8, [2, 1, 2]))

    def test_doctor_reports_the_opt_in_restart(self) -> None:
        with mock.patch.dict(os.environ, {"MODE8_COMFY_START": "art-gpu start"}):
            code, doc = run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertEqual((doc["comfy_start"], doc["comfy_start_source"]), ("art-gpu start", "env"))

    def test_studio_ready_document_renders_for_people(self) -> None:
        from mode8.humanize import Ctx, render_report, style_for

        doc = {"ok": True, "url": "http://127.0.0.1:8420/?token=t", "lan_url": None, "project_root": "/p",
               "project_initialized": False, "comfy_url": "http://127.0.0.1:8188"}
        text = render_report("studio", doc, Ctx(style_for(io.StringIO())))
        self.assertIn("Mode 8 Studio is running: http://127.0.0.1:8420/?token=t", text)
        self.assertIn("Ctrl-C", text)


if __name__ == "__main__":
    unittest.main()
