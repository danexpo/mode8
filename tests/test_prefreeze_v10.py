"""Regression tests for the v1.0 pre-freeze fixes.

One test class per fix: deterministic frame naming, distinct UI / font manifests, the indexed
re-ingest filter, symlink-safe writes, up-front export validation, `--animations`, Unity GUID
defaults, `maps --name`, typed public API, project-version enforcement on writes, broken pipes,
picklable errors, `mode8 init` config conflicts, small MCP / CLI / CSS / text-writer fixes, the
documented sidecar keys, and `--palette` resolution. No GPU, ComfyUI or network.
"""
from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import pickle
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from timeouts import TimeLimitMixin  # noqa: E402
from mode8 import cli, mcp_server  # noqa: E402
from mode8.errors import InputError
from mode8.engines.unity import guid_for
from mode8.export import (
    EXPORT_FORMATS,
    export_sprites,
    frame_name_for_path,
    load_animations_file,
)
from mode8.font import export_font
from mode8.pixelize import load_palette
from mode8.project import (
    SIDECAR_FRAMES_KEYS,
    SIDECAR_KEYS,
    ConflictError,
    LayeredAssetError,
    Mode8Project,
    ProjectVersionError,
    init_project,
)
from mode8.starters import TEMPLATES, scaffold_project
from mode8.ui import generate_ui

try:  # shared Studio test harness (needs starlette)
    from tests import test_studio as ts
except ImportError:  # pragma: no cover - run from inside tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_studio as ts  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")
ALL_FORMATS = list(EXPORT_FORMATS)


def run_cli(*argv) -> tuple[int, dict]:
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([str(a) for a in argv])
    except SystemExit as exc:
        out = buf.getvalue().strip().splitlines()
        return int(exc.code), (json.loads(out[-1]) if out else {})
    out = buf.getvalue().strip().splitlines()
    return code, (json.loads(out[-1]) if out else {})


def _sprite(i: int = 0, size=(12, 16)) -> Image.Image:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    w, h = size
    for x in range(3, w - 3):
        for y in range(2 + i % 3, h):
            im.putpixel((x, y), (224, 48, 40, 255))
    for x in range(3, w - 3):
        im.putpixel((x, h - 1), (0, 0, 0, 255))
    im.putpixel((w // 2, 4 + i % 3), (252, 248, 232, 255))
    return im


def _frames_dir(d: Path, stems) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for i, stem in enumerate(stems):
        _sprite(i).save(d / f"{stem}.png")
    return d


def _tree(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


# ---------------------------------------------------------------------------
# 1. Frame naming
# ---------------------------------------------------------------------------

class TestFrameNaming(_Tmp):
    def test_rule_strips_only_a_leading_name_prefix(self) -> None:
        cases = {("hero_walk_0.png", "hero"): "walk_0", ("walk_0.png", "hero"): "walk_0",
                 ("run_a.png", "x"): "run_a", ("1.png", "sprite"): "1", ("hero_.png", "hero"): "hero_",
                 ("herox_idle.png", "hero"): "herox_idle", ("hero_hero_idle.png", "hero"): "hero_idle"}
        for (fname, name), want in cases.items():
            with self.subTest(fname=fname):
                self.assertEqual(frame_name_for_path(f"/x/{fname}", name), want)

    def test_names_that_the_old_heuristic_lost(self) -> None:
        for stems, name in ((["walk_left", "walk_right", "walk_up"], "dirs"), (["run_a", "run_b"], "r"),
                            (["1", "2", "3"], "n"), (["dirs_walk_left", "dirs_walk_right"], "dirs")):
            with self.subTest(stems=stems):
                src = _frames_dir(self.dir / f"in_{name}_{len(stems)}", stems)
                rep = export_sprites(str(src), str(self.dir / f"out_{name}_{len(stems)}"), name=name,
                                     formats=["atlas"])
                want = [s[len(name) + 1:] if s.startswith(name + "_") else s for s in stems]
                self.assertEqual(rep["frames"], want)

    def test_adding_a_frame_never_renames_the_others(self) -> None:
        src = _frames_dir(self.dir / "f", ["walk_0", "walk_1"])
        a = export_sprites(str(src), str(self.dir / "a"), name="hero", formats=["atlas"])
        _sprite(5).save(src / "idle.png")
        b = export_sprites(str(src), str(self.dir / "b"), name="hero", formats=["atlas"])
        self.assertEqual(a["frames"], ["walk_0", "walk_1"])
        self.assertEqual(sorted(b["frames"]), ["idle", "walk_0", "walk_1"])
        # the normal `<name>_<frame>.png` layout (mode8 anim --prefix hero) keeps its frame names
        src2 = _frames_dir(self.dir / "g", ["hero_idle", "hero_walk_0", "hero_walk_1", "hero"])
        c = export_sprites(str(src2), str(self.dir / "c"), name="hero", formats=["atlas"])
        self.assertEqual(c["frames"], ["idle", "walk_0", "walk_1"])
        self.assertEqual([Path(p).name for p in c["skipped"]], ["hero.png"])

    def test_explicit_mapping_input(self) -> None:
        src = _frames_dir(self.dir / "f", ["a", "b"])
        rep = export_sprites({"walk_left": _sprite(1), "walk_right": str(src / "b.png")}, str(self.dir / "o"),
                             name="dirs", formats=["atlas", "godot"],
                             animations={"walk": {"frames": ["walk_left", "walk_right"], "fps": 6, "loop": True}})
        self.assertEqual(rep["frames"], ["walk_left", "walk_right"])
        self.assertEqual(rep["sources"], [None, str(src / "b.png")])
        self.assertEqual(rep["animations"]["walk"]["fps"], 6)
        for bad in ({"": _sprite()}, {"x": 5}, {"x": str(self.dir / "missing.png")}):
            with self.assertRaises(ValueError):
                export_sprites(bad, str(self.dir / "bad"), name="n", formats=["atlas"])
        self.assertFalse((self.dir / "bad").exists())


class TestStudioFrameNames(ts._StudioCase):
    with_comfy = False

    def test_studio_exports_frame_names_verbatim(self) -> None:
        from mode8.importer import import_to_project

        strip = Image.new("RGBA", (48, 16), (0, 0, 0, 0))
        for i in range(3):
            strip.paste(_sprite(i, (16, 16)), (16 * i, 0))
        sp = Path(self._tmp.name) / "strip.png"
        strip.save(sp)
        for names, asset in ((["walk_left", "walk_right", "walk_up"], "dirs"), (["run_a", "run_b", "run_c"], "runner"),
                             (["1", "2", "3"], "nums")):
            import_to_project(str(sp), str(self.root), asset, cell_size=(16, 16), frame_names=names)
            r = self.post(f"/api/assets/{asset}/export", {"formats": ["atlas", "godot", "gif"]})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["frames"], names)
            cli_rep = export_sprites(str(self.root / "assets" / asset / "frames"), str(self.root / "cli" / asset),
                                     name=asset, formats=["atlas"])
            self.assertEqual(sorted(cli_rep["frames"]), sorted(names))


# ---------------------------------------------------------------------------
# 2. UI / font manifests  +  3. indexed re-ingest
# ---------------------------------------------------------------------------

class TestManifestNames(_Tmp):
    def test_ui_and_font_with_one_name_share_a_folder(self) -> None:
        out = self.dir / "shared"
        ui = generate_ui("panel", str(out), name="game")
        font = export_font(str(out), name="game")
        self.assertEqual(Path(ui["json"]).name, "game_ui.json")
        self.assertEqual(Path(font["json"]).name, "game_font.json")
        self.assertEqual(json.loads((out / "game_ui.json").read_text())["name"], "game")
        self.assertEqual(json.loads((out / "game_font.json").read_text())["format"], "mode8-bitmap-font")
        code, res = run_cli("ui", "--kinds", "panel", "--out-dir", self.dir / "c", "--name", "g")
        self.assertEqual(code, 0, res)
        code, res2 = run_cli("font", "--out-dir", self.dir / "c", "--name", "g")
        self.assertEqual(code, 0, res2)
        self.assertTrue((self.dir / "c" / "g_ui.json").is_file() and (self.dir / "c" / "g_font.json").is_file())
        # a source re-export's one-piece manifest is a UI manifest too
        rex = generate_ui("panel", str(self.dir / "re"), name="g", source=str(self.dir / "c" / "g_panel.png"),
                          margins=(4, 4, 4, 4))
        self.assertEqual(Path(rex["json"]).name, "g_panel_ui.json")

    def test_starter_outputs(self) -> None:
        from mode8 import starters

        rep = scaffold_project(self.dir / "p", "platformer")
        # BC15: the UI kit and the font live inside the starter's Godot project (godot/art/ui, godot/art/font)
        self.assertIn(f"{starters.UI_DIR}/ui_ui.json", rep["outputs"]["ui_kit"]["files"])
        self.assertIn(f"{starters.FONT_DIR}/font_font.json", rep["outputs"]["font"]["files"])
        self.assertTrue(starters.UI_DIR.startswith("godot/") and starters.FONT_DIR.startswith("godot/"))
        again = scaffold_project(self.dir / "p", "platformer")
        self.assertFalse(again["outputs"]["ui_kit"]["written"])

    def test_indexed_output_is_not_reingested(self) -> None:
        d = _frames_dir(self.dir / "f", ["hero_idle", "hero_walk_0"])
        first = export_sprites(str(d), str(d), name="hero", formats=["indexed", "normal", "emission"])
        self.assertTrue((d / "hero_indexed.png").is_file())
        again = export_sprites(str(d), str(d), name="hero", formats=["indexed", "normal", "emission"])
        self.assertEqual(again["frames"], first["frames"])
        self.assertEqual(again["frames"], ["idle", "walk_0"])


# ---------------------------------------------------------------------------
# 4. Symlink-safe writes
# ---------------------------------------------------------------------------

class TestSymlinkSafeWrites(_Tmp):
    def _victims(self, out: Path, names) -> dict[Path, bytes]:
        out.mkdir(parents=True, exist_ok=True)
        victims: dict[Path, bytes] = {}
        vdir = self.dir / "victims"
        vdir.mkdir(exist_ok=True)
        for i, n in enumerate(sorted(names)):
            v = vdir / f"{out.name}_{i}.txt"
            data = f"outside file {n}\n".encode()
            v.write_bytes(data)
            (out / n).symlink_to(v)
            victims[v] = data
        return victims

    def _check(self, out: Path, names, victims) -> None:
        for v, data in victims.items():
            self.assertEqual(v.read_bytes(), data, f"{v} was written through a symlink")
        for n in names:
            self.assertFalse((out / n).is_symlink(), n)
            self.assertTrue((out / n).is_file(), n)

    def test_export_every_format(self) -> None:
        src = _frames_dir(self.dir / "f", ["idle", "walk_0", "walk_1", "attack"])
        probe = export_sprites(str(src), str(self.dir / "probe"), name="hero", formats=ALL_FORMATS, palette=HERO_PAL)
        names = sorted({Path(f).name for f in probe["files"]})
        self.assertGreater(len(names), 15)
        out = self.dir / "out"
        victims = self._victims(out, names)
        export_sprites(str(src), str(out), name="hero", formats=ALL_FORMATS, palette=HERO_PAL)
        self._check(out, names, victims)
        self.assertEqual(_tree(out), _tree(self.dir / "probe"))

    def test_ui_font_and_starter_force(self) -> None:
        probe = generate_ui("all", str(self.dir / "pu"), name="ui")
        names = sorted({Path(f).name for f in probe["files"]})
        out = self.dir / "u"
        victims = self._victims(out, names)
        generate_ui("all", str(out), name="ui")
        self._check(out, names, victims)
        fprobe = export_font(str(self.dir / "pf"), name="font")
        fnames = sorted({Path(f).name for f in fprobe["files"]})
        fout = self.dir / "fo"
        victims = self._victims(fout, fnames)
        export_font(str(fout), name="font")
        self._check(fout, fnames, victims)
        # starters: scaffold_project(force=True) rewrites the UI kit (godot/art/ui/*, BC15) and the font
        root = self.dir / "proj"
        rep = scaffold_project(root, "isometric")
        kit_dir = root / rep["outputs"]["ui_kit"]["dir"]
        kit = [Path(f).name for f in rep["outputs"]["ui_kit"]["files"]]
        for n in kit:
            (kit_dir / n).unlink()
        victims = self._victims(kit_dir, kit)
        scaffold_project(root, "isometric", force=True)
        self._check(kit_dir, kit, victims)

    def test_mode8_maps(self) -> None:
        src = _frames_dir(self.dir / "f", ["torch"])
        out = self.dir / "m"
        victims = self._victims(out, ["torch_n.png", "torch_e.png"])
        cli_code, res = run_cli("maps", src / "torch.png", "--out-dir", out)
        self.assertEqual(cli_code, 0, res)
        self._check(out, ["torch_n.png", "torch_e.png"], victims)


class TestStudioSymlinkExport(ts._StudioCase):
    with_comfy = False

    def test_studio_export_replaces_symlinks(self) -> None:
        self.create()
        r = self.post("/api/assets/hero/export", {"formats": ["love2d", "atlas", "aseprite", "pixi"]})
        self.assertEqual(r.status_code, 200, r.text)
        out = self.root / "exports" / "hero"
        names = sorted(p.name for p in out.iterdir())
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        victims = {}
        for i, n in enumerate(names):
            v = outside / f"{i}.txt"
            v.write_text(f"keep {n}\n")
            (out / n).unlink()
            (out / n).symlink_to(v)
            victims[v] = v.read_bytes()
        r = self.post("/api/assets/hero/export", {"formats": ["love2d", "atlas", "aseprite", "pixi"]})
        self.assertEqual(r.status_code, 200, r.text)
        for v, data in victims.items():
            self.assertEqual(v.read_bytes(), data)
        for n in names:
            self.assertFalse((out / n).is_symlink(), n)


# ---------------------------------------------------------------------------
# 5. Validate every export option before writing
# ---------------------------------------------------------------------------

class TestExportValidation(_Tmp):
    def setUp(self) -> None:
        super().setUp()
        self.src = _frames_dir(self.dir / "f", ["idle_0", "idle_1"])

    def _rejects(self, **kw) -> None:
        out = self.dir / "out"
        with self.assertRaises(ValueError):
            export_sprites(str(self.src), str(out), name="a", **kw)
        self.assertFalse(out.exists(), kw)

    def test_bad_options_leave_out_dir_untouched(self) -> None:
        fmts = ["atlas", "pixi", "emission", "gif"]
        self._rejects(formats=fmts, emissive="bogus")
        self._rejects(formats=fmts, emissive_exclude="zzz")
        self._rejects(formats=["atlas", "gif"], emissive="bogus")  # checked even without a lighting map
        self._rejects(formats=fmts, gif_scale=0)
        self._rejects(formats=fmts, gif_scale=True)
        self._rejects(formats=fmts, fps=0)
        self._rejects(formats=fmts, fps=True)
        self._rejects(formats=fmts, fps="8")
        self._rejects(formats=fmts, bevel=0)
        for bad_fps in (0, -4, True, "8", float("nan"), None):
            self._rejects(formats=["css"], animations={"idle": {"frames": ["idle_0", "idle_1"], "fps": bad_fps}})
        self._rejects(formats=["css"], animations={"idle": {"frames": ["idle_0"], "loop": "yes"}})
        self._rejects(formats=["css"], animations={"idle": {"frames": "idle_0"}})
        self._rejects(formats=["css"], animations=["idle_0"])
        ok = export_sprites(str(self.src), str(self.dir / "ok"), name="a", formats=["atlas"],
                            animations={"idle": {"frames": ["idle_0", "idle_1"], "fps": 2.5, "loop": False}})
        self.assertEqual(ok["animations"]["idle"], {"frames": ["idle_0", "idle_1"], "fps": 2.5, "loop": False})

    def test_cli_rejects_before_writing(self) -> None:
        for extra in (["--formats", "atlas,pixi,emission", "--emissive", "bogus"], ["--gif-scale", "0"],
                      ["--fps", "0"]):
            out = self.dir / "cli_out"
            code, res = run_cli("export", self.src, "--out-dir", out, "--name", "a", *extra)
            self.assertEqual(code, 2, (extra, res))  # InputError
            self.assertFalse(out.exists(), extra)


# ---------------------------------------------------------------------------
# 6. --animations / MCP animations / starter hint == Studio
# ---------------------------------------------------------------------------

class TestAnimationsArg(_Tmp):
    def test_plain_and_sidecar_files(self) -> None:
        plain = self.dir / "anims.json"
        plain.write_text(json.dumps({"idle": {"frames": ["idle_0"], "fps": 3, "loop": False}}))
        self.assertEqual(load_animations_file(plain)["idle"]["fps"], 3)
        side = self.dir / "master.m8.json"
        side.write_text(json.dumps({"schema": "mode8.asset/1", "frames": {"animations": {
            "walk": {"frames": ["walk_0", "walk_1"], "fps": 10, "loop": True}}}}))
        self.assertEqual(load_animations_file(side), {"walk": {"frames": ["walk_0", "walk_1"], "fps": 10, "loop": True}})
        bare = self.dir / "bare.m8.json"
        bare.write_text(json.dumps({"schema": "mode8.asset/1", "name": "x"}))
        self.assertIsNone(load_animations_file(bare))
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps({"idle": {"frames": ["a"], "fps": 0}}))
        for p in (bad, self.dir / "missing.json"):
            with self.assertRaises(ValueError):
                load_animations_file(p)
        src = _frames_dir(self.dir / "f", ["walk_0", "walk_1"])
        code, res = run_cli("export", src, "--out-dir", self.dir / "o", "--name", "w", "--formats", "atlas",
                            "--animations", side)
        self.assertEqual(code, 0, res)
        self.assertEqual(res["animations"]["walk"]["fps"], 10)
        code, res = run_cli("export", src, "--out-dir", self.dir / "o2", "--name", "w", "--animations", bad)
        self.assertEqual(code, 2, res)  # InputError
        self.assertFalse((self.dir / "o2").exists())

    def test_mcp_animations(self) -> None:
        src = _frames_dir(self.dir / "f", ["walk_0", "walk_1"])
        rep, _, err = mcp_server.call_tool_sync("mode8_export", {
            "inputs": str(src), "out_dir": str(self.dir / "m"), "name": "w", "formats": ["atlas"],
            "animations": {"walk": {"frames": ["walk_0", "walk_1"], "fps": 3, "loop": False}}})
        self.assertFalse(err, rep)
        self.assertEqual(rep["animations"]["walk"], {"frames": ["walk_0", "walk_1"], "fps": 3, "loop": False})
        self.assertIn("animations", mcp_server._tool_specs()["mode8_export"]["schema"]["properties"])
        rep, _, err = mcp_server.call_tool_sync("mode8_export", {
            "inputs": str(src), "out_dir": str(self.dir / "m2"), "animations": {"walk": {"frames": ["walk_0"],
                                                                                        "fps": -1}}})
        self.assertTrue(err, rep)
        self.assertFalse((self.dir / "m2").exists())


class TestStarterExportMatchesStudio(ts._StudioCase):
    with_comfy = False

    def setUp(self) -> None:
        super().setUp()
        self.reports = {t: scaffold_project(self.root, t, force=True) for t in ("platformer", "scifi")}

    def _cli_from_hint(self, rep: dict, out: Path) -> dict:
        hint = next(c for c in rep["next"] if c.startswith("mode8 export"))
        argv = shlex.split(hint)[1:]
        if "--out-dir" in argv:  # the long form: frames + the sidecar's recorded animations
            self.assertIn("--animations", argv)
            argv[argv.index("--out-dir") + 1] = str(out)
        else:  # round 2 (T5-5): `mode8 export ASSET` reads frames and timing from the project itself
            self.assertEqual(len([a for a in argv if not a.startswith("-")]), 2, hint)
            argv += ["--out-dir", str(out)]
        with contextlib.chdir(self.root):  # BC15: the hints are relative to the project root
            code, res = run_cli(*argv)
        self.assertEqual(code, 0, res)
        return res

    def test_next_hint_animations_equal_studio(self) -> None:
        for template, rep in self.reports.items():
            with self.subTest(template=template):
                lead = "hero" if template == "platformer" else "mech"
                cli_res = self._cli_from_hint(rep, Path(self._tmp.name) / f"cli_{template}")
                r = self.post(f"/api/assets/{lead}/export", {"formats": ["atlas", "godot", "gif"]})
                self.assertEqual(r.status_code, 200, r.text)
                studio = r.json()
                self.assertEqual(cli_res["animations"], studio["animations"])
                self.assertEqual(sorted(cli_res["frames"]), sorted(studio["frames"]))
        sc = json.loads((self.root / "assets" / "mech" / "master.m8.json").read_text())
        from mode8.anim import RIG_ANIMATIONS

        # T2: the mech idle breathes at 4 fps held 2,1,2,1 ticks (round 1: one `breath` frame at 3 fps); both
        # differ from the names-only inference (8 fps, even), so equality proves the sidecar was read
        idle = RIG_ANIMATIONS["mech"]["idle"]
        self.assertEqual((idle["fps"], idle["durations"]), (4, [2, 1, 2, 1]))
        self.assertEqual(sc["frames"]["animations"]["idle"]["fps"], idle["fps"])
        self.assertEqual(cli_res["animations"]["idle"]["fps"], idle["fps"])
        self.assertEqual(cli_res["animations"]["idle"]["durations"], idle["durations"])
        # a UI piece's states are one-shot animations; the sidecar carries that to the CLI as well
        side = self.root / "assets" / "ui_button" / "master.m8.json"
        code, res = run_cli("export", self.root / "assets" / "ui_button" / "frames", "--out-dir",
                            Path(self._tmp.name) / "btn", "--name", "ui_button", "--animations", side)
        self.assertEqual(code, 0, res)
        self.assertTrue(all(a["loop"] is False for a in res["animations"].values()))
        r = self.post("/api/assets/ui_button/export", {"formats": ["atlas"]})
        self.assertEqual(r.json()["animations"], res["animations"])


# ---------------------------------------------------------------------------
# 7. Unity GUID defaults
# ---------------------------------------------------------------------------

class TestUnityGuidDefaults(ts._StudioCase):
    with_comfy = False

    def test_same_default_everywhere(self) -> None:
        self.create()
        r = self.post("/api/assets/hero/export", {"formats": ["unity"]})
        self.assertEqual(r.status_code, 200, r.text)
        studio_guid = r.json()["unity"]["guid"]
        self.assertEqual(studio_guid, guid_for("hero", "hero_atlas.png"))
        r = self.post("/api/assets/hero/export", {"formats": ["unity"], "guid_namespace": "game_a"})
        self.assertEqual(r.json()["unity"]["guid"],
                         guid_for("hero", "hero_atlas.png", namespace="game_a"))
        self.assertEqual(self.post("/api/assets/hero/export", {"formats": ["unity"], "guid_namespace": 5}).status_code,
                         400)
        frames = self.root / "assets" / "hero"
        code, res = run_cli("export", frames / "master.png", "--out-dir", Path(self._tmp.name) / "c", "--name", "hero",
                            "--formats", "unity")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["unity"]["guid"], studio_guid)
        self.assertNotIn("experimental", res["unity"])
        self.assertEqual(res["unity"]["stability"], "experimental")
        code, res = run_cli("export", frames / "master.png", "--out-dir", Path(self._tmp.name) / "d", "--name", "hero",
                            "--formats", "unity", "--guid-namespace", "game_a")
        self.assertEqual(res["unity"]["guid"], guid_for("hero", "hero_atlas.png", namespace="game_a"))
        rep, _, err = mcp_server.call_tool_sync("mode8_export", {
            "inputs": str(frames / "master.png"), "out_dir": str(Path(self._tmp.name) / "e"), "name": "hero",
            "formats": "unity"})
        self.assertFalse(err, rep)
        self.assertEqual(rep["unity"]["guid"], studio_guid)
        flags = {s for a in cli._subparser(cli._build_parser(), "export")._actions for s in a.option_strings}
        self.assertIn("--guid-namespace", flags)
        self.assertNotIn("--unity-guid-namespace", flags)


# ---------------------------------------------------------------------------
# 8. maps --name
# ---------------------------------------------------------------------------

class TestMapsName(_Tmp):
    def test_single_and_multiple_inputs(self) -> None:
        src = _frames_dir(self.dir / "f", ["master", "torch"])
        code, res = run_cli("maps", src / "master.png", "--out-dir", self.dir / "a", "--name", "hero")
        self.assertEqual(code, 0, res)
        self.assertEqual(sorted(p.name for p in (self.dir / "a").iterdir()), ["hero_e.png", "hero_n.png"])
        code, res = run_cli("maps", src, "--out-dir", self.dir / "b", "--name", "hero")
        self.assertEqual(code, 0, res)
        self.assertEqual(sorted(p.name for p in (self.dir / "b").iterdir()),
                         ["hero_master_e.png", "hero_master_n.png", "hero_torch_e.png", "hero_torch_n.png"])
        code, res = run_cli("maps", src / "torch.png", "--out-dir", self.dir / "c")
        self.assertEqual(sorted(p.name for p in (self.dir / "c").iterdir()), ["torch_e.png", "torch_n.png"])
        rep, _, err = mcp_server.call_tool_sync("mode8_maps", {"inputs": str(src / "master.png"),
                                                               "out_dir": str(self.dir / "m"), "name": "hero"})
        self.assertFalse(err, rep)
        self.assertEqual(sorted(Path(f).name for f in rep["files"]), ["hero_e.png", "hero_n.png"])


# ---------------------------------------------------------------------------
# 9. Typed public API
# ---------------------------------------------------------------------------

class TestTypedPublicApi(TimeLimitMixin, unittest.TestCase):
    time_limit = 150  # runs a subprocess

    def test_type_checking_block_mirrors_exports(self) -> None:
        import mode8

        tree = ast.parse((REPO_ROOT / "mode8" / "__init__.py").read_text(encoding="utf-8"))
        block = next(n for n in tree.body if isinstance(n, ast.If) and getattr(n.test, "id", None) == "TYPE_CHECKING")
        seen = {}
        for node in block.body:
            self.assertIsInstance(node, ast.ImportFrom)
            for alias in node.names:
                self.assertEqual(alias.asname, alias.name)  # `as` re-export, so checkers treat it as public
                seen[alias.name] = node.module
        self.assertEqual(seen, mode8._EXPORTS)

    def test_import_stays_lazy(self) -> None:
        code = "import sys, json, mode8; print(json.dumps(sorted(m for m in sys.modules if m.startswith('mode8.'))))"
        proc = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), [])


# ---------------------------------------------------------------------------
# 10. Project format version enforced on every write
# ---------------------------------------------------------------------------

class TestProjectVersionOnWrites(_Tmp):
    def test_writes_to_a_newer_project_raise_and_write_nothing(self) -> None:
        root = self.dir / "p"
        init_project(root, default_size=(8, 8))
        proj = Mode8Project(root)
        proj.create_asset("hero", master=_sprite(0, (8, 8)), actor="cli")
        proj.save_master("hero", _sprite(1, (8, 8)), actor="cli")
        proj.undo("hero", actor="cli")
        cfg = (root / "mode8.toml").read_text()
        (root / "mode8.toml").write_text(re.sub(r"(?m)^version = \d+", "version = 2", cfg))
        before = _tree(root)
        fresh = Mode8Project(root)
        layer = {"id": "base", "name": "Base", "visible": True, "opacity": 255}
        calls = {
            "save_master": lambda p: p.save_master("hero", _sprite(2, (8, 8)), actor="cli"),
            "undo": lambda p: p.undo("hero", actor="cli"),
            "redo": lambda p: p.redo("hero", actor="cli"),
            "save_layer_stack": lambda p: p.save_layer_stack("hero", [layer], {"base": _sprite(3, (8, 8))}),
            "create_asset": lambda p: p.create_asset("x", master=_sprite(0, (8, 8))),
            "save_config": lambda p: p.save_config({"name": "x"}),
            "candidate_dir": lambda p: p.candidate_dir("job1"),
        }
        for label, fn in calls.items():
            with self.subTest(op=label):
                with self.assertRaises(ProjectVersionError):
                    fn(fresh)
        self.assertEqual(_tree(root), before)
        self.assertFalse((root / ".mode8" / "candidates" / "job1").exists())

    def test_init_on_a_newer_project_creates_nothing(self) -> None:
        root = self.dir / "q"
        root.mkdir()
        (root / "mode8.toml").write_text('name = "q"\nversion = 2\n')
        with self.assertRaises(ProjectVersionError):
            init_project(root)
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["mode8.toml"])
        code, res = run_cli("init", root)
        self.assertEqual(code, 3, res)
        self.assertEqual(res["error"]["type"], "ProjectVersionError")
        with self.assertRaises(ProjectVersionError):
            scaffold_project(root, "isometric")
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["mode8.toml"])


# ---------------------------------------------------------------------------
# 11. Broken pipe  +  12. picklable errors
# ---------------------------------------------------------------------------

class TestBrokenPipe(TimeLimitMixin, unittest.TestCase):
    time_limit = 150  # reads a subprocess's stdout: fail, never block

    def test_closed_stdout_exits_runtime_without_traceback(self) -> None:
        proc = subprocess.Popen([sys.executable, "-m", "mode8.cli", "schema"], cwd=REPO_ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        head = proc.stdout.read(50)  # unbuffered: close the pipe after exactly 50 bytes, like `head -c 50`
        proc.stdout.close()
        _, err = proc.communicate(timeout=120)
        self.assertEqual(len(head), 50)
        self.assertEqual(proc.returncode, cli.RUNTIME, err.decode())
        self.assertNotIn(b"BrokenPipeError", err)
        self.assertNotIn(b"Exception ignored", err)

    def test_in_process(self) -> None:
        class Broken(io.StringIO):
            def write(self, s):
                raise BrokenPipeError(32, "Broken pipe")

            def flush(self):
                raise BrokenPipeError(32, "Broken pipe")

            def fileno(self):
                return 1

        with mock.patch.object(sys, "stdout", Broken()), mock.patch("os.dup2") as dup2:
            self.assertEqual(cli.main(["schema"]), cli.RUNTIME)
            self.assertEqual(cli.main(["init", "--default-size", "0x0"]), cli.RUNTIME)  # usage error output
        self.assertTrue(dup2.called)
        from mode8.exitcodes import DESCRIPTIONS
        self.assertIn("stdout is closed", DESCRIPTIONS["RUNTIME"])


class TestPicklableErrors(unittest.TestCase):
    def test_round_trip(self) -> None:
        import mode8

        from mode8.errors import AssetExistsError, NotFoundError, NothingToRedoError, NothingToUndoError

        errors = [ConflictError("assets/a/master.png", "a" * 64, "b" * 64),
                  ProjectVersionError("too new", path="/p/mode8.toml", project_version=2),
                  LayeredAssetError("layered", asset="hero", layer_count=3),
                  InputError("bad value", path="/p/mode8.toml", conflicts={"--name": {"given": "x"}}),
                  NotFoundError("missing", path="/p/x.png"),
                  NothingToUndoError("nothing to undo", asset="hero", can_undo=False, can_redo=True),
                  NothingToRedoError("nothing to redo", asset="hero", can_undo=True, can_redo=False),
                  AssetExistsError("asset already exists: hero", asset="hero", path="assets/hero")]
        public = {n for n in mode8.__all__ if isinstance(getattr(mode8, n), type)
                  and issubclass(getattr(mode8, n), BaseException)}
        self.assertEqual(public, {type(e).__name__ for e in errors})
        for exc in errors:
            with self.subTest(type=type(exc).__name__):
                back = pickle.loads(pickle.dumps(exc))
                self.assertIs(type(back), type(exc))
                self.assertEqual(str(back), str(exc))
                self.assertEqual(vars(back), vars(exc))


# ---------------------------------------------------------------------------
# 13. mode8 init on existing projects
# ---------------------------------------------------------------------------

class TestInitConfig(_Tmp):
    def test_report_shape_and_conflicts(self) -> None:
        root = self.dir / "p"
        code, res = run_cli("init", root, "--name", "Game", "--default-palette", "cyberpunk_neon", "--default-size", "16x24")
        self.assertEqual(code, 0, res)
        self.assertEqual(set(res), {"ok", "project_root", "created", "config"})
        self.assertEqual(res["project_root"], str(root.resolve()))
        self.assertTrue(res["created"])
        self.assertEqual(res["config"]["default_size"], [16, 24])
        toml = (root / "mode8.toml").read_text()
        self.assertNotIn("[export]", toml)
        self.assertNotIn("out_dir", toml)
        code, again = run_cli("init", root, "--name", "Game", "--default-size", "16x24")
        self.assertEqual(code, 0, again)
        self.assertFalse(again["created"])
        self.assertEqual(again["config"]["name"], "Game")
        for flag, value in (("--default-palette", "nes_crimson_hero"), ("--default-size", "32x32"),
                            ("--name", "Other"), ("--default-palette", "does_not_exist")):
            with self.subTest(flag=flag, value=value):
                code, err = run_cli("init", root, flag, value)
                self.assertEqual(code, 2, err)  # an InputError (with path + conflicts extras)
                self.assertEqual(err["error"]["type"], "InputError")
                self.assertIn(flag, err["error"]["conflicts"])
                self.assertIn("mode8.toml", err["error"]["msg"])
        self.assertEqual((root / "mode8.toml").read_text(), toml)

    def test_palette_is_validated_before_anything_is_created(self) -> None:
        root = self.dir / "new"
        code, res = run_cli("init", root, "--default-palette", "does_not_exist")
        self.assertEqual(code, 2, res)
        self.assertEqual(res["error"]["type"], "InputError")
        self.assertIn("does_not_exist", res["error"]["msg"])
        self.assertFalse(root.exists())
        pal_file = self.dir / "mine.gpl"
        pal_file.write_bytes(Path(HERO_PAL).read_bytes())
        self.assertEqual(run_cli("init", self.dir / "a", "--default-palette", pal_file)[0], 0)
        local = self.dir / "b"
        (local / "palettes").mkdir(parents=True)
        (local / "palettes" / "house.gpl").write_bytes(Path(HERO_PAL).read_bytes())
        self.assertEqual(run_cli("init", local, "--default-palette", "house")[0], 0)

    def test_old_configs_with_export_table_still_load(self) -> None:
        root = self.dir / "old"
        root.mkdir()
        (root / "mode8.toml").write_text('name = "old"\nversion = 1\n\n[export]\nout_dir = "export"\nformat = "png"\n')
        cfg = Mode8Project(root).load_config()
        self.assertEqual(cfg["export"], {"out_dir": "export", "format": "png"})
        code, res = run_cli("init", root)
        self.assertEqual(code, 0, res)
        self.assertFalse(res["created"])
        from mode8.schema import CONFIG_KEYS
        self.assertNotIn("export", CONFIG_KEYS)


# ---------------------------------------------------------------------------
# 14. Small fixes
# ---------------------------------------------------------------------------

class TestSmallFixes(_Tmp):
    def test_mcp_font_scale_and_empty_formats(self) -> None:
        rep, _, err = mcp_server.call_tool_sync("mode8_font", {"out_dir": str(self.dir / "f"), "scale": 2.0})
        self.assertFalse(err, rep)
        self.assertEqual(rep["scale"], 2)
        for args in ({"scale": 2.5}, {"scale": True}, {"formats": []}, {"formats": ""}):
            with self.subTest(args=args):
                rep, _, err = mcp_server.call_tool_sync("mode8_font", {"out_dir": str(self.dir / "g"), **args})
                self.assertTrue(err, rep)
        for tool, args in (("mode8_ui", {"out_dir": str(self.dir / "u"), "formats": []}),
                           ("mode8_export", {"inputs": str(_frames_dir(self.dir / "fr", ["a"])),
                                             "out_dir": str(self.dir / "e"), "formats": []})):
            with self.subTest(tool=tool):
                rep, _, err = mcp_server.call_tool_sync(tool, args)
                self.assertTrue(err, rep)
                self.assertEqual((rep["error"]["type"], rep["error"].get("param")), ("InputError", "formats"), rep)
        self.assertFalse((self.dir / "g").exists() or (self.dir / "u").exists() or (self.dir / "e").exists())

    def test_init_size_usage_is_the_init_usage(self) -> None:
        code, res = run_cli("init", self.dir / "x", "--default-size", "0x0")
        self.assertEqual(code, 2)
        self.assertTrue(res["error"]["usage"].startswith("usage: mode8 init"), res)
        self.assertFalse((self.dir / "x").exists())

    def test_css_pixelated_wins(self) -> None:
        src = _frames_dir(self.dir / "f", ["idle"])
        export_sprites(str(src), str(self.dir / "c"), name="h", formats=["css"])
        text = (self.dir / "c" / "h.css").read_text()
        self.assertRegex(text, r"image-rendering: crisp-edges;\s+image-rendering: pixelated;")

    def test_ui_manifest_res_prefix_is_normalized(self) -> None:
        rep = generate_ui("panel", str(self.dir / "u"), godot_res_prefix="res://assets/ui///")
        manifest = json.loads(Path(rep["json"]).read_text())
        self.assertEqual(manifest["godot"]["res_prefix"], "res://assets/ui")

    def test_text_writers_use_lf_newlines(self) -> None:
        """No text-mode write in the package relies on the platform newline (CRLF on Windows)."""
        pat = re.compile(r"open\([^)]*[\"'][wa]t?[\"']")
        offenders = []
        for path in sorted((REPO_ROOT / "mode8").rglob("*.py")):
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pat.search(line) and "newline=" not in line:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{i}: {line.strip()}")
        self.assertEqual(offenders, [])
        src = _frames_dir(self.dir / "f", ["idle", "walk_0"])
        rep = export_sprites(str(src), str(self.dir / "o"), name="h", formats=ALL_FORMATS, palette=HERO_PAL)
        for f in rep["files"]:
            if f.endswith((".json", ".tres", ".tscn", ".lua", ".css", ".html", ".meta", ".hex", ".gdshader")):
                self.assertNotIn(b"\r\n", Path(f).read_bytes(), f)


# ---------------------------------------------------------------------------
# 15. Every sidecar key any writer produces is documented
# ---------------------------------------------------------------------------

class TestSidecarKeysDocumented(ts._StudioCase):
    with_comfy = False

    def test_all_writers(self) -> None:
        from mode8.importer import import_to_project

        for template in TEMPLATES:
            scaffold_project(self.root, template, force=True)
        self.create("knight")
        self.create("btn", archetype=None, ui_kind="button", style="flat")
        self.create("tile1", archetype=None, art_type="icon")  # BC: gen --art-type tile was removed
        self.assertEqual(self.post("/api/assets/knight/parts", {"mode": "default"}).status_code, 200)
        self.assertEqual(self.post("/api/assets/knight/rig", {}).status_code, 200)
        self.assertEqual(self.post("/api/assets/tile1/draft", {"archetype": "knight_right"}).status_code, 200)
        rep, _, err = mcp_server.call_tool_sync("mode8_project_create_asset", {
            "project_root": str(self.root), "name": "agent_hero", "archetype": "knight_right", "art_type": "sprite"})
        self.assertFalse(err, rep)
        strip = Image.new("RGBA", (32, 16), (0, 0, 0, 0))
        strip.paste(_sprite(0, (16, 16)), (0, 0))
        strip.paste(_sprite(1, (16, 16)), (16, 0))
        sp = Path(self._tmp.name) / "strip.png"
        strip.save(sp)
        import_to_project(str(sp), str(self.root), "imported", cell_size=(16, 16), art_type="sprite")
        seen: set[str] = set()
        frame_keys: set[str] = set()
        for sc_path in sorted((self.root / "assets").glob("*/master.m8.json")):
            sc = json.loads(sc_path.read_text())
            seen |= set(sc)
            if isinstance(sc.get("frames"), dict):
                frame_keys |= set(sc["frames"])
        self.assertTrue({"tile_kind", "ui", "starter", "import", "frames", "archetype"} <= seen)
        self.assertEqual(seen - set(SIDECAR_KEYS), set())
        self.assertEqual(frame_keys - set(SIDECAR_FRAMES_KEYS), set())
        desc = SIDECAR_KEYS["frames"]["description"]
        for key in SIDECAR_FRAMES_KEYS:
            self.assertIn(key, desc)


# ---------------------------------------------------------------------------
# 16. --palette takes a bundled name or a path
# ---------------------------------------------------------------------------

class TestExportPaletteArg(_Tmp):
    def test_project_palette_by_path(self) -> None:
        root = self.dir / "p"
        init_project(root)
        (root / "palettes").mkdir(exist_ok=True)
        (root / "palettes" / "mine.gpl").write_bytes(Path(HERO_PAL).read_bytes())
        src = _frames_dir(self.dir / "f", ["idle"])
        cwd = os.getcwd()
        os.chdir(root)
        try:
            # BC14: inside a project a palette name resolves to <root>/palettes/<name>.gpl (then bundled names)
            code, res = run_cli("export", src, "--out-dir", self.dir / "a", "--formats", "indexed", "--palette", "mine")
            self.assertEqual(code, 0, res)
            self.assertEqual(res["indexed"]["colors"], len(load_palette(HERO_PAL)) + 1)  # + transparent index 0
            code, res = run_cli("export", src, "--out-dir", self.dir / "b", "--formats", "indexed",
                                "--palette", "palettes/mine.gpl")
            self.assertEqual(code, 0, res)
        finally:
            os.chdir(cwd)
        # outside the project the name means nothing: an InputError naming --palette, with close bundled names
        code, res = run_cli("export", src, "--out-dir", self.dir / "c", "--formats", "indexed", "--palette", "mine")
        self.assertEqual(code, 2, res)
        self.assertEqual((res["error"]["type"], res["error"]["param"]), ("InputError", "palette"))
        self.assertIn("mine", res["error"]["msg"])
        skill = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("pass them by name to `--palette`", skill)
        self.assertIn("--palette palettes/<name>.gpl", skill)


if __name__ == "__main__":
    unittest.main()
