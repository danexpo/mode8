"""Regression tests for the post-1.0 fix track F1 (animation, verify, export, engines).

`verify` never passes when it checked nothing (and walks a project's `assets/` recursively), `--check-anim`
holds airborne animations (jump / hurt) to horizontal drift only and lists excluded frames, `anim --frames
<animation>` selects the whole animation, `anim` writes a `<prefix>.anim.json` timing sidecar that `export`
reads, the atlas `meta.frameTags` has every animation, the Godot body shape reaches the feet, and the
export / anim / engine InputErrors carry `error.param` (missing export inputs are NotFoundError + `path`).
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import cli
from mode8.anim import AIRBORNE_ANIMATIONS, animate_image, animate_sprite, load_rig_file
from mode8.drafts import make_draft
from mode8.errors import InputError, NotFoundError
from mode8.export import export_sprites, load_animations_file, timing_sidecar_animations
from mode8.verify import check_animation_stability, run_verify, verify_assets


def _run(*argv: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(list(argv))
    return code, json.loads(buf.getvalue())


def _body(size=(20, 32), dy=0, dx=0) -> Image.Image:
    arr = np.zeros((size[1], size[0], 4), dtype=np.uint8)
    arr[6 + dy:size[1] - 2 + dy, 6 + dx:14 + dx] = (200, 60, 40, 255)
    return Image.fromarray(arr, "RGBA")


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _write(self, folder: Path, frames: dict[str, Image.Image]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for name, im in frames.items():
            im.save(folder / f"{name}.png")


class _Starter(_Tmp):
    """One platformer starter project per test class (deterministic, a few hundred ms)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._ctd = tempfile.TemporaryDirectory()
        cls.proj = Path(cls._ctd.name) / "plat"
        code, res = _run("init", str(cls.proj), "--template", "platformer")
        assert code == 0, res

    @classmethod
    def tearDownClass(cls) -> None:
        cls._ctd.cleanup()


# --------------------------------------------------------------------------------------------
# F1.1 verify false greens
# --------------------------------------------------------------------------------------------

class TestVerifyNothingToCheck(_Starter):
    def test_project_assets_dir_is_walked_recursively(self) -> None:
        code, res = _run("verify", "--assets-dir", str(self.proj / "assets"))
        self.assertEqual(code, 0, res)
        self.assertGreater(res["assets_checked"], 14)  # every master + every frame, not 0
        files = {r["file"] for r in run_verify(assets_dir=self.proj / "assets")["failed_assets"]}
        self.assertEqual(files, set())
        rep = verify_assets(self.proj / "assets", recursive=True)
        self.assertIn("hero/master.png", {r["file"] for r in rep["results"]})
        self.assertIn("hero/frames/jump.png", {r["file"] for r in rep["results"]})

    def test_empty_dir_is_an_input_error(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        code, res = _run("verify", "--assets-dir", str(empty))
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["type"], "InputError")
        self.assertEqual(res["error"]["param"], "assets_dir")
        self.assertIn("nothing to verify", res["error"]["msg"])
        with self.assertRaises(InputError):
            run_verify(assets_dir=empty)

    def test_everything_excluded_is_an_input_error(self) -> None:
        code, res = _run("verify", "--assets-dir", str(self.proj / "assets"), "--exclude", "*")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["param"], "assets_dir")
        self.assertIn("exclude", res["error"]["msg"])

    def test_non_recursive_api_hints_at_subfolders(self) -> None:
        with self.assertRaises(InputError) as ctx:
            verify_assets(self.proj / "assets")  # the Python API keeps recursive=False by default
        self.assertIn("subfolders", str(ctx.exception))

    def test_flat_frames_dir_with_check_anim_is_an_input_error(self) -> None:
        frames = self.proj / "assets" / "hero" / "frames"
        code, res = _run("verify", "--assets-dir", str(frames), "--check-anim")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["type"], "InputError")
        self.assertEqual(res["error"]["param"], "include_root")
        self.assertIn("--include-root", res["error"]["msg"])
        code, res = _run("verify", "--assets-dir", str(frames), "--check-anim", "--include-root")
        self.assertEqual(code, 0, res)
        self.assertIn(".", res["animations"])

    def test_check_anim_without_any_frame_folder_is_an_input_error(self) -> None:
        self._write(self.tmp / "a", {"tree": _body()})
        with self.assertRaises(InputError) as ctx:
            run_verify(assets_dir=self.tmp / "a", check_anim=True)
        self.assertEqual(ctx.exception.extra["param"], "assets_dir")

    def test_asset_folder_is_not_an_animation(self) -> None:
        rep = run_verify(assets_dir=self.proj / "assets", check_anim=True)
        self.assertIn("hero/frames", rep["animations"])
        self.assertNotIn("hero", rep["animations"])  # master.png + draft.png are not frames

    def test_excluded_animation_frames_are_listed(self) -> None:
        root = self.tmp / "assets"
        self._write(root, {"lone": _body()})
        self._write(root / "hop", {"h0": _body(), "h1": _body(), "h2": _body(dy=-6)})
        rep = verify_assets(root, check_anim=True, exclude=["h2.png"])  # non-recursive lint
        self.assertEqual(rep["excluded"], ["hop/h2.png"])
        self.assertTrue(rep["animation_pass"])
        out = run_verify(assets_dir=root, check_anim=True, exclude=["h2.png"])
        self.assertEqual(out["excluded"], ["hop/h2.png"])


# --------------------------------------------------------------------------------------------
# F1.2 per-animation anchor rule
# --------------------------------------------------------------------------------------------

class TestCheckAnimAnchors(_Starter):
    def test_platformer_starter_passes_check_anim(self) -> None:
        code, res = _run("verify", "--assets-dir", str(self.proj / "assets"), "--check-anim")
        self.assertEqual(code, 0, res)
        self.assertTrue(res["animation_pass"])
        hero = res["animations"]["hero/frames"]
        self.assertEqual(hero["reference"], "idle")
        # Airborne animations skip the foot line and bbox height; pose animations (a weapon thrust out, a
        # recoil) skip the bbox width; everything else is checked.
        airborne = {s["frame"]: s for s in hero["skipped_checks"] if s["checks"] == ["foot_drift", "bbox_height"]}
        pose = {s["frame"]: s for s in hero["skipped_checks"] if s["checks"] == ["bbox_width"]}
        self.assertEqual(set(airborne), {"jump", "hurt"})
        # a jump spreads the limbs on purpose; T2's attack is windup, strike, recover
        self.assertEqual(set(pose), {"windup", "attack", "recover", "hurt", "jump"})
        self.assertEqual(pose["windup"]["animation"], "attack")
        self.assertEqual(pose["recover"]["animation"], "attack")
        self.assertEqual(len(hero["skipped_checks"]), len(airborne) + len(pose))
        self.assertFalse(any(s["frame"].startswith(("walk", "idle")) for s in hero["skipped_checks"]))
        rows = {r["name"]: r for r in hero["frames"]}
        self.assertEqual(rows["jump"]["anchor"], "airborne")
        self.assertEqual(rows["walk_0"]["anchor"], "grounded")
        self.assertLess(rows["jump"]["foot_drift_y"], -2)  # the drift is still reported, just not failed

    def test_airborne_frames_still_check_horizontal_drift(self) -> None:
        rep = check_animation_stability({"idle": _body(), "jump": _body(dy=-5, dx=6)})
        kinds = {(i["frame"], i["kind"]) for i in rep["issues"]}
        self.assertEqual(kinds, {("jump", "center_drift")})

    def test_grounded_frames_still_fail_foot_drift(self) -> None:
        rep = check_animation_stability({"idle": _body(), "walk_0": _body(dy=-4), "jump": _body(dy=-5)})
        self.assertEqual([(i["frame"], i["kind"]) for i in rep["issues"]], [("walk_0", "foot_drift")])
        self.assertEqual({s["frame"] for s in rep["skipped_checks"]}, {"jump"})  # airborne + pose (width)

    def test_prefixed_frame_names(self) -> None:
        rep = check_animation_stability({"hero_idle": _body(), "hero_hurt": _body(dy=-3), "hero_jump": _body(dy=-5)})
        self.assertTrue(rep["pass"], rep["issues"])
        self.assertEqual(rep["reference"], "hero_idle")
        self.assertEqual({s["animation"] for s in rep["skipped_checks"]}, {"hero_hurt", "hero_jump"})

    def test_airborne_frame_is_never_the_reference(self) -> None:
        rep = check_animation_stability({"jump": _body(dy=-5), "walk_0": _body(), "walk_1": _body()})
        self.assertEqual(rep["reference"], "walk_0")
        self.assertTrue(rep["pass"])

    def test_airborne_names_cover_the_builtin_rigs(self) -> None:
        self.assertTrue({"jump", "hurt"} <= AIRBORNE_ANIMATIONS)
        master = Image.open(self.proj / "assets" / "hero" / "master.png").convert("RGBA")
        frames, _ = animate_image(master, "humanoid")
        self.assertTrue(check_animation_stability(frames)["pass"])


# --------------------------------------------------------------------------------------------
# F1.3 --frames <animation> selects the whole animation
# --------------------------------------------------------------------------------------------

IDLE4 = ["idle", "idle_1", "idle_2", "idle_3"]  # T2 (BC-T2a): Mode 8 1.0's `breath` frame is now `idle_1`


class TestFramesFilter(_Tmp):
    def test_idle_keeps_breath(self) -> None:
        # `--frames idle` selects the whole breathing idle (idle, idle_1..3), not just the `idle` frame.
        for arch, rig in (("topdown_hero", "topdown"), ("mech_right", "mech"), ("boss_quadruped_left", "boss_quadruped")):
            make_draft(arch, str(self.tmp / f"{arch}.png"))
            master = Image.open(self.tmp / f"{arch}.png").convert("RGBA")
            frames, meta = animate_image(master, rig, frames=["idle"])
            self.assertEqual(list(frames), IDLE4, rig)
            self.assertEqual(meta["animations"]["idle"]["frames"], IDLE4)

    def test_cli_frames_idle_and_plain_frame_names(self) -> None:
        make_draft("topdown_hero", str(self.tmp / "td.png"))
        code, res = _run("anim", str(self.tmp / "td.png"), "--rig", "topdown", "--out-dir", str(self.tmp / "o"),
                         "--frames", "idle")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["frame_names"], IDLE4)
        code, res = _run("anim", str(self.tmp / "td.png"), "--rig", "topdown", "--out-dir", str(self.tmp / "o2"),
                         "--frames", "idle_1,walk_1")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["frame_names"], ["idle_1", "walk_1"])

    def test_unknown_frame_has_param(self) -> None:
        make_draft("humanoid_right", str(self.tmp / "h.png"))
        code, res = _run("anim", str(self.tmp / "h.png"), "--rig", "humanoid", "--out-dir", str(self.tmp / "o"),
                         "--frames", "moonwalk")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["param"], "frames")

    def test_rig_errors_have_param(self) -> None:
        bad = self.tmp / "rig.json"
        bad.write_text(json.dumps({"parts": {}, "frames": {}}))
        with self.assertRaises(InputError) as ctx:
            load_rig_file(str(bad))
        self.assertEqual(ctx.exception.extra["param"], "rig_file")
        make_draft("humanoid_right", str(self.tmp / "h.png"))
        with self.assertRaises(InputError) as ctx:
            animate_sprite(str(self.tmp / "h.png"), "centaur", str(self.tmp / "o"))
        self.assertEqual(ctx.exception.extra["param"], "rig")


# --------------------------------------------------------------------------------------------
# F1.4 timing sidecar
# --------------------------------------------------------------------------------------------

class TestTimingSidecar(_Tmp):
    def setUp(self) -> None:
        super().setUp()
        make_draft("knight_right", str(self.tmp / "hero.png"))
        self.frames_dir = self.tmp / "frames"
        self.res = animate_sprite(str(self.tmp / "hero.png"), "humanoid", str(self.frames_dir))

    def test_anim_writes_sidecar(self) -> None:
        path = Path(self.res["timing_sidecar"])
        self.assertEqual(path, self.frames_dir / "hero.anim.json")
        doc = json.loads(path.read_text())
        self.assertEqual(doc["schema"], "mode8.anim/1")
        self.assertEqual(doc["prefix"], "hero")
        self.assertEqual(doc["frames"]["windup"], "hero_windup.png")
        self.assertEqual(doc["animations"]["attack"], {"frames": ["windup", "attack", "recover"], "fps": 8,
                                                       "loop": False, "durations": [2, 1, 2]})

    # T2 (round 2): the humanoid attack plays at 8 fps, the same as the inference default, so the sidecar is
    # told apart by the walk (10 fps in the rig, 8 when re-inferred) and the attack's ticks (sidecar only).
    def test_export_reads_sidecar_fps(self) -> None:
        out = export_sprites(str(self.frames_dir), str(self.tmp / "x"), name="hero", formats=["atlas", "godot"])
        self.assertEqual(out["timing_sidecar"], str(self.frames_dir / "hero.anim.json"))
        self.assertEqual(out["animations"]["walk"]["fps"], 10)  # not re-inferred as 8
        self.assertEqual(out["animations"]["attack"]["durations"], [2, 1, 2])  # inference has no ticks
        self.assertEqual(out["animations"]["idle"]["fps"], 4)
        tres = Path(out["godot"]["tres"]).read_text()
        self.assertRegex(tres, r'"name": &"walk",\n"speed": 10\.0')
        meta = json.loads(Path(out["atlas"]["json"]).read_text())
        self.assertEqual(meta["frames"]["walk_0"]["duration"], 100)
        self.assertEqual([meta["frames"][f]["duration"] for f in ("windup", "attack", "recover")], [250, 125, 250])

    def test_export_name_differs_from_anim_prefix(self) -> None:
        out = export_sprites(str(self.frames_dir), str(self.tmp / "x"), name="player", formats=["atlas"])
        self.assertEqual(out["animations"]["hero_attack"],
                         {"frames": ["hero_windup", "hero_attack", "hero_recover"], "fps": 8, "loop": False,
                          "durations": [2, 1, 2]})
        self.assertEqual(out["animations"]["hero_walk"]["fps"], 10)
        self.assertEqual(out["animations"]["hero_idle"]["fps"], 4)

    def test_cli_export_and_animations_flag(self) -> None:
        code, res = _run("export", str(self.frames_dir), "--out-dir", str(self.tmp / "c"), "--name", "hero",
                         "--formats", "atlas")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["animations"]["walk"]["fps"], 10)
        self.assertEqual(res["animations"]["attack"]["durations"], [2, 1, 2])
        anims = load_animations_file(self.res["timing_sidecar"])
        self.assertEqual(anims["walk"]["fps"], 10)
        self.assertEqual(anims["attack"]["durations"], [2, 1, 2])

    def test_explicit_animations_win_and_no_sidecar_is_none(self) -> None:
        out = export_sprites(str(self.frames_dir), str(self.tmp / "x"), name="hero", formats=["atlas"],
                             animations={"attack": {"frames": ["windup", "attack"], "fps": 12, "loop": False}})
        self.assertIsNone(out["timing_sidecar"])
        self.assertEqual(out["animations"]["attack"]["fps"], 12)
        plain = self.tmp / "plain"
        self._write(plain, {"walk_0": _body(), "walk_1": _body()})
        self.assertIsNone(export_sprites(str(plain), str(self.tmp / "y"), formats=["atlas"])["timing_sidecar"])

    def test_timing_sidecar_animations_helper(self) -> None:
        paths = {f"f{i}": str(p) for i, p in enumerate(sorted(self.frames_dir.glob("*.png")))}
        anims, path = timing_sidecar_animations(paths)
        self.assertEqual(path, str(self.frames_dir / "hero.anim.json"))
        key = {Path(p).name: k for k, p in paths.items()}
        self.assertEqual(anims["attack"]["frames"],
                         [key["hero_windup.png"], key["hero_attack.png"], key["hero_recover.png"]])
        self.assertEqual(timing_sidecar_animations({}), (None, None))

    def test_frames_without_sidecar_entry_are_still_inferred(self) -> None:
        _body().save(self.frames_dir / "hero_dance_0.png")
        _body().save(self.frames_dir / "hero_dance_1.png")
        out = export_sprites(str(self.frames_dir), str(self.tmp / "x"), name="hero", formats=["atlas"])
        self.assertEqual(out["animations"]["dance"]["frames"], ["dance_0", "dance_1"])
        self.assertEqual(out["animations"]["walk"]["fps"], 10)  # the sidecar's, not re-inferred
        self.assertEqual(out["animations"]["attack"]["durations"], [2, 1, 2])


# --------------------------------------------------------------------------------------------
# F1.5 every animation gets a frameTag
# --------------------------------------------------------------------------------------------

class TestFrameTags(_Starter):
    def test_non_contiguous_animation_is_packed_contiguously(self) -> None:
        frames = self.proj / "assets" / "hero" / "frames"
        out = export_sprites(str(frames), str(self.tmp / "x"), name="hero",
                             formats=["atlas", "pixi", "phaser", "css", "love2d"])
        meta = json.loads(Path(out["atlas"]["json"]).read_text())
        tags = {t["name"]: (t["from"], t["to"]) for t in meta["meta"]["frameTags"]}
        self.assertEqual(set(tags), set(out["animations"]))
        order = out["frames"]
        for aname, anim in out["animations"].items():
            lo, hi = tags[aname]
            self.assertEqual(order[lo:hi + 1], anim["frames"], aname)
        for fmt in ("pixi", "css", "love2d"):
            self.assertEqual(sorted(out[fmt]["animations"]), sorted(out["animations"]), fmt)
        self.assertEqual(len(out["phaser"]["animations"]), len(out["animations"]))
        phaser = json.loads(Path(out["phaser"]["anims_json"]).read_text())
        anims = phaser["anims"] if isinstance(phaser, dict) else phaser
        attack = next(a for a in anims if a["key"].endswith("attack"))
        self.assertEqual([f["frame"] for f in attack["frames"]], ["windup", "attack", "recover"])


# --------------------------------------------------------------------------------------------
# F1.6 Godot body shape stands on the floor
# --------------------------------------------------------------------------------------------

def _body_shape_bottom(tscn: str) -> float:
    size = re.search(r'id="RectangleShape2D_body"\]\nsize = Vector2\(([-\d.]+), ([-\d.]+)\)', tscn)
    pos = re.search(r'\[node name="CollisionShape2D" type="CollisionShape2D" parent="\."\]\n'
                    r'position = Vector2\(([-\d.]+), ([-\d.]+)\)', tscn)
    return float(pos.group(2)) + float(size.group(2)) / 2


class TestGodotBodyShape(_Starter):
    def test_body_shape_reaches_the_feet(self) -> None:
        frames = self.proj / "assets" / "hero" / "frames"
        master = self.proj / "assets" / "hero" / "master.png"
        out = export_sprites(str(frames), str(self.tmp / "s"), name="hero", formats=["godot_scene"])
        self.assertEqual(_body_shape_bottom(Path(out["godot_scene"]["tscn"]).read_text()), 0.0)
        parts = self.tmp / "parts.png"
        code, res = _run("parts", str(master), "--out", str(parts), "--rig", "humanoid")
        self.assertEqual(code, 0, res)
        out = export_sprites(str(frames), str(self.tmp / "p"), name="hero", formats=["godot_scene"],
                             parts=str(parts), master=str(master))
        self.assertEqual(_body_shape_bottom(Path(out["godot_scene"]["tscn"]).read_text()), 0.0)


# --------------------------------------------------------------------------------------------
# F1.7 error details
# --------------------------------------------------------------------------------------------

class TestErrorDetails(_Starter):
    def test_export_missing_input_is_not_found_with_path(self) -> None:
        missing = str(self.tmp / "missing.png")
        code, res = _run("export", missing, "--out-dir", str(self.tmp / "o"))
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["type"], "NotFoundError")
        self.assertEqual(res["error"]["path"], missing)
        with self.assertRaises(NotFoundError) as ctx:
            export_sprites([missing], str(self.tmp / "o"))
        self.assertEqual(ctx.exception.extra["path"], missing)
        with self.assertRaises(NotFoundError):
            export_sprites({"idle": missing}, str(self.tmp / "o"))

    def test_export_params(self) -> None:
        frames = str(self.proj / "assets" / "hero" / "frames")
        code, res = _run("export", frames, "--out-dir", str(self.tmp / "o"), "--fps", "0")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["param"], "fps")
        for kwargs, param in (({"formats": ["atlas", "bogus"]}, "formats"), ({"formats": []}, "formats"),
                              ({"fps": 0}, "fps"), ({"gif_scale": 0}, "gif_scale"),
                              ({"godot_res_prefix": "assets"}, "godot_res_prefix"),
                              ({"animations": {"walk": "walk_0"}}, "animations"),
                              ({"formats": ["indexed"], "palette": "gameboy_dmg"}, "palette"),
                              ({"formats": ["unity"], "engine_options": {"pixels_per_unit": 0}}, "pixels_per_unit")):
            with self.subTest(param=param, kwargs=kwargs), self.assertRaises(InputError) as ctx:
                export_sprites(frames, str(self.tmp / "o"), **kwargs)
            self.assertEqual(ctx.exception.extra.get("param"), param)

    def test_indexed_off_palette_cli(self) -> None:
        code, res = _run("export", str(self.proj / "assets" / "hero" / "frames"), "--out-dir", str(self.tmp / "o"),
                         "--formats", "indexed", "--palette", "gameboy_dmg")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["param"], "palette")
        self.assertIn("off-palette", res["error"]["msg"])


if __name__ == "__main__":
    unittest.main()
