"""Offline unit and CLI tests for Mode 8."""
from __future__ import annotations

from mode8.errors import InputError, NotFoundError
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from timeouts import TimeLimitMixin  # noqa: E402
from mode8 import cli  # noqa: E402
from mode8.anim import RIG_ANIMATIONS, RIGS, animate_sprite  # noqa: E402
from mode8.drafts import ARCHETYPES, DRAFT_SIZES, make_draft  # noqa: E402
from mode8.ramps import declared_ramps  # noqa: E402
from mode8.lint import add_outer_outline, clean_stray_islands, lint_sprite
from mode8.pixelize import load_palette, pixelize
from mode8.tile import TILE_KINDS, generate_tile
from mode8.verify import check_animation_stability, run_verify, verify_assets

REPO_ROOT = Path(__file__).resolve().parent.parent
PALETTES_DIR = REPO_ROOT / "mode8" / "palettes"


class TestMode8Pipeline(TimeLimitMixin, unittest.TestCase):
    time_limit = 300  # runs `python -m mode8.cli` subprocesses

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_load_all_bundled_palettes_non_black_interior(self) -> None:
        # BC12: every bundled palette lives in mode8/palettes/ (the 8 NES palettes moved from artkit/) and
        # declares its material ramps; the deliberately tiny 4-color Game Boy and 2-color 1-bit palettes
        # are bundled too.
        gpls = sorted(PALETTES_DIR.glob("*.gpl"))
        self.assertGreaterEqual(len(gpls), 16)
        small = {"gameboy_dmg.gpl": 4, "monochrome_1bit.gpl": 2}
        for gpl in gpls:
            pal = load_palette(str(gpl))
            self.assertGreaterEqual(len(pal), small.get(gpl.name, 7), f"{gpl.name} too small")
            # Interior character/tile palettes must never include pure black (0,0,0)
            self.assertNotIn((0, 0, 0), [tuple(int(v) for v in c) for c in pal], f"{gpl.name} must not contain #000000")
            self.assertTrue(declared_ramps(str(gpl)), f"{gpl.name} declares no #ramp")
        self.assertFalse((REPO_ROOT / "artkit").exists())

    def test_drafts_all_archetypes_lint_clean(self) -> None:
        pal_path = str(PALETTES_DIR / "nes_crimson_hero.gpl")
        for arch in ARCHETYPES:
            out = self.tmp / f"{arch}.png"
            info = make_draft(arch, str(out), palette_path=pal_path)
            self.assertTrue(out.exists())
            lint = lint_sprite(str(out), size=tuple(info["size"]), palette=pal_path)
            self.assertTrue(lint["pass"], f"{arch} failed lint: {lint}")

    def test_pixelize_keys_magenta_before_palette_snap(self) -> None:
        # Construct an image with solid magenta background and a crimson square
        src = self.tmp / "magenta_src.png"
        arr = np.zeros((32, 32, 4), dtype=np.uint8)
        arr[:, :, :3] = (255, 0, 255)
        arr[:, :, 3] = 255
        arr[8:24, 8:24, :3] = (224, 48, 40)
        Image.fromarray(arr, "RGBA").save(src)

        out = self.tmp / "pixelized.png"
        pal = load_palette(str(PALETTES_DIR / "nes_crimson_hero.gpl"))
        pixelize(str(src), str(out), size=(16, 16), palette=pal, bg="transparent")  # BC-T1a: was "corners"

        im = np.array(Image.open(out).convert("RGBA"))
        # Corners MUST remain fully transparent (not snapped into bright crimson!)
        self.assertEqual(int(im[0, 0, 3]), 0)
        self.assertEqual(int(im[0, 15, 3]), 0)
        self.assertEqual(int(im[15, 0, 3]), 0)
        self.assertEqual(int(im[15, 15, 3]), 0)
        # Center square MUST remain opaque
        self.assertEqual(int(im[8, 8, 3]), 255)

    def test_lint_rejects_semitransparent_and_mirrored_facing(self) -> None:
        pal_path = str(PALETTES_DIR / "nes_crimson_hero.gpl")
        draft_path = self.tmp / "hero_draft.png"
        make_draft("humanoid_right", str(draft_path), palette_path=pal_path)

        # 1. Exact copy passes draft IoU & facing check (BC10: the humanoid draft is 64x72 now)
        good = lint_sprite(str(draft_path), size=DRAFT_SIZES["humanoid_right"], palette=pal_path, draft=str(draft_path))
        self.assertTrue(good["pass"], good)
        self.assertEqual(good["metrics"]["draft_iou"], 1.0)
        self.assertEqual(good["metrics"]["pose_match"], 1.0)  # BC6: the advisory name of the same measure

        # 2. Horizontally flipped asymmetric sprite must fail mirrored-facing check
        im = Image.open(draft_path).convert("RGBA")
        asym = np.zeros((32, 24, 4), dtype=np.uint8)
        asym[4:28, 3:11] = (224, 48, 40, 255)  # strictly on the left side
        asym[10:16, 11:21] = (248, 212, 76, 255)  # long weapon pointing right
        asym_draft = self.tmp / "asym_draft.png"
        asym_flip = self.tmp / "asym_flip.png"
        Image.fromarray(asym, "RGBA").save(asym_draft)
        Image.fromarray(asym[:, ::-1, :], "RGBA").save(asym_flip)
        flip_res = lint_sprite(str(asym_flip), draft=str(asym_draft))
        self.assertFalse(flip_res["pass"])
        self.assertTrue(any(e["rule"] == "facing" for e in flip_res["errors"]), f"Expected facing error: {flip_res}")

        # 3. Semi-transparent pixel fails binary alpha check
        semi_path = self.tmp / "semi.png"
        arr = np.array(im)
        arr[0, 0] = (224, 48, 40, 128)
        Image.fromarray(arr, "RGBA").save(semi_path)
        semi_res = lint_sprite(str(semi_path))
        self.assertFalse(semi_res["pass"])
        self.assertTrue(any(e["rule"] == "alpha" for e in semi_res["errors"]))

    def test_outline_and_clean_stray_islands(self) -> None:
        arr = np.zeros((24, 24, 4), dtype=np.uint8)
        arr[6:18, 6:18] = (224, 48, 40, 255)
        arr[1, 1] = (224, 48, 40, 255)  # 1px stray island
        im = Image.fromarray(arr, "RGBA")
        cleaned = clean_stray_islands(im, min_px=3)
        c_arr = np.array(cleaned)
        self.assertEqual(int(c_arr[1, 1, 3]), 0)
        self.assertEqual(int(c_arr[10, 10, 3]), 255)

        outlined = add_outer_outline(cleaned)
        o_arr = np.array(outlined)
        # Adjacent pixel just outside main square should now be pure black outline
        self.assertEqual(tuple(int(x) for x in o_arr[5, 10]), (0, 0, 0, 255))

    def test_anim_all_rigs_preserve_palette_and_binary_alpha(self) -> None:
        pal_path = str(PALETTES_DIR / "nes_crimson_hero.gpl")
        rig_to_arch = {
            "humanoid": ("humanoid_right", "right"),
            "quadruped": ("quadruped_left", "left"),
            "boss_quadruped": ("boss_quadruped_left", "left"),
            "flyer": ("flyer", "left"),
            "topdown": ("topdown_hero", None),
            "mech": ("mech_right", "right"),
            "vehicle": ("starfighter", None),
            "blob": ("slime", None),  # round 2 (T2): slimes squash, stretch and hop
        }
        self.assertEqual(set(rig_to_arch.keys()), set(RIGS))
        for rig, (arch, facing) in rig_to_arch.items():
            master = self.tmp / f"{rig}_master.png"
            make_draft(arch, str(master), palette_path=pal_path)
            # Add 1px black outer outline like `mode8 gen --outline-black`
            add_outer_outline(Image.open(master)).save(master)
            out_dir = self.tmp / f"anim_{rig}"
            sheet = self.tmp / f"anim_{rig}_sheet.png"
            res = animate_sprite(str(master), rig, str(out_dir), prefix=rig, facing=facing, sheet_path=str(sheet))
            self.assertGreaterEqual(len(res["frames"]), 2)
            self.assertTrue(sheet.exists())

            master_colors = set(
                tuple(int(v) for v in px[:3])
                for px in np.array(Image.open(master).convert("RGBA")).reshape(-1, 4)
                if px[3] > 0
            )
            for fpath in res["frames"]:
                p = Path(fpath)
                fname = p.stem
                self.assertTrue(p.exists(), f"Missing frame {fname}")
                lint = lint_sprite(str(p))
                self.assertTrue(lint["pass"], f"{rig}/{fname} failed lint: {lint}")
                f_arr = np.array(Image.open(p).convert("RGBA")).reshape(-1, 4)
                f_colors = set(tuple(int(v) for v in px[:3]) for px in f_arr if px[3] > 0)
                # Zero palette boiling: every color in every frame must come from master (plus optional #000000 outline)
                extra = f_colors - master_colors - {(0, 0, 0)}
                self.assertEqual(extra, set(), f"{rig}/{fname} introduced off-master colors: {extra}")

    def test_tile_all_kinds_binary_alpha(self) -> None:
        pal_path = str(PALETTES_DIR / "nes_cobalt_brick.gpl")
        hero = self.tmp / "hero_for_portrait.png"
        make_draft("humanoid_right", str(hero), palette_path=str(PALETTES_DIR / "nes_crimson_hero.gpl"))

        for kind in TILE_KINDS:
            out = self.tmp / f"tile_{kind}.png"
            res = generate_tile(
                kind,
                str(out),
                palette_path=pal_path,
                source=str(hero) if kind == "hud_portrait" else None,
            )
            self.assertTrue(out.exists(), f"{kind} did not create file")
            lint = lint_sprite(str(out), size=tuple(res["size"]))
            self.assertTrue(lint["pass"], f"tile {kind} failed lint: {lint}")

    def test_cli_json_contracts_and_exit_codes(self) -> None:
        pal_path = str(PALETTES_DIR / "nes_crimson_hero.gpl")
        draft_out = self.tmp / "cli_draft.png"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT)

        p1 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "draft", "humanoid_right", "--palette", pal_path, "--out", str(draft_out)],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        d1 = json.loads(p1.stdout)
        self.assertEqual(d1["archetype"], "humanoid_right")
        self.assertEqual(d1["size"], list(DRAFT_SIZES["humanoid_right"]))  # BC3/BC10

        p2 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "lint", str(draft_out), "--size", "x".join(map(str, d1["size"])),
             "--palette", pal_path, "--draft", str(draft_out)],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        d2 = json.loads(p2.stdout)
        self.assertTrue(d2["pass"])

        # Wrong size should exit 1
        p3 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "lint", str(draft_out), "--size", "16x16"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p3.returncode, 1)
        d3 = json.loads(p3.stdout)
        self.assertFalse(d3["pass"])

        # Bundled palette by short name + anim --frames + export + verify
        anim_dir = self.tmp / "cli_anim"
        p4 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "anim", str(draft_out), "--rig", "humanoid", "--frames", "idle,walk", "--out-dir", str(anim_dir), "--prefix", "hero"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        d4 = json.loads(p4.stdout)
        # the whole idle and walk animations, in canonical order (T2: idle..idle_3, walk_0..walk_5)
        idle_walk = RIG_ANIMATIONS["humanoid"]["idle"]["frames"] + RIG_ANIMATIONS["humanoid"]["walk"]["frames"]
        self.assertEqual(d4["frame_names"], idle_walk)
        self.assertEqual(len(idle_walk), 10)

        exp_dir = self.tmp / "cli_export"
        p5 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "export", str(anim_dir), "--out-dir", str(exp_dir), "--name", "hero", "--formats", "atlas,godot,gif"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        d5 = json.loads(p5.stdout)
        self.assertEqual(d5["frame_count"], len(idle_walk))

        p6 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "verify", "--assets-dir", str(anim_dir), "--palette", "nes_crimson_hero"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p6.returncode, 0, p6.stdout + p6.stderr)
        d6 = json.loads(p6.stdout)
        self.assertTrue(d6["pass"])

        # lint --fix repairs semi-transparent pixels and exits 0
        bad_path = self.tmp / "semi_cli.png"
        arr = np.array(Image.open(draft_out).convert("RGBA"))
        arr[0, 0] = (224, 48, 40, 128)
        Image.fromarray(arr, "RGBA").save(bad_path)
        fixed_path = self.tmp / "fixed_cli.png"
        p7 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "lint", str(bad_path), "--palette", "nes_crimson_hero", "--fix", "--out", str(fixed_path)],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p7.returncode, 0, p7.stdout + p7.stderr)
        d7 = json.loads(p7.stdout)
        self.assertTrue(d7["pass"])
        self.assertIn("fixed", d7)

        # A missing input path is a structured NotFoundError (an InputError): exit 2, not a traceback
        p8 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "lint", str(self.tmp / "does_not_exist.png")],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p8.returncode, 2)
        d8 = json.loads(p8.stdout)
        self.assertFalse(d8["ok"])
        self.assertEqual(d8["error"]["type"], "NotFoundError")

        # setup --dry-run returns structured JSON
        p9 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "setup", "--comfy-dir", str(self.tmp / "comfy"), "--preset", "kleinedit", "--dry-run"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        d9 = json.loads(p9.stdout)
        self.assertTrue(d9["dry_run"])
        self.assertGreaterEqual(len(d9["files"]), 3)

        # doctor against unreachable port exits 1 cleanly with JSON
        p10 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "doctor", "--comfy-url", "http://127.0.0.1:1"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p10.returncode, 1)
        d10 = json.loads(p10.stdout)
        self.assertFalse(d10["reachable"])

        # init, parts, anim --parts, autotile, aseprite round-trip, and cast --dry-run
        proj_dir = self.tmp / "cli_proj"
        p11 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "init", str(proj_dir), "--name", "demo"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertTrue((proj_dir / "mode8.toml").exists())
        self.assertEqual(json.loads(p11.stdout)["config"]["name"], "demo")

        parts_out = self.tmp / "hero_parts.png"
        p12 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "parts", str(draft_out), "--rig", "humanoid", "--out", str(parts_out)],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertTrue(parts_out.exists())
        self.assertIn("legend", json.loads(p12.stdout))

        parts_anim_dir = self.tmp / "parts_anim"
        parts_sheet = self.tmp / "parts_anim_sheet.png"
        p13 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "anim", str(draft_out), "--rig", "humanoid", "--parts", str(parts_out), "--frames", "idle,walk_0", "--sheet", str(parts_sheet), "--out-dir", str(parts_anim_dir), "--prefix", "hero"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        d13 = json.loads(p13.stdout)
        self.assertEqual(d13["frame_names"], ["idle", "walk_0"])
        self.assertEqual(d13["sheet"], str(parts_sheet))
        self.assertTrue(parts_sheet.exists())

        # verify --exclude skips non-sprite PNGs cleanly
        (parts_anim_dir / "hero_sheet.png").write_bytes(parts_sheet.read_bytes())
        p_vex = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "verify", "--assets-dir", str(parts_anim_dir), "--palette", "nes_crimson_hero", "--exclude", "*_sheet.png"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p_vex.returncode, 0, p_vex.stdout + p_vex.stderr)
        d_vex = json.loads(p_vex.stdout)
        self.assertTrue(d_vex["pass"])
        self.assertEqual(d_vex["assets_checked"], 2)
        self.assertEqual(d_vex["excluded"], ["hero_sheet.png"])

        # lint --check-interior-black --fix repairs interior pure black pixels
        ib_arr = np.zeros((16, 16, 4), dtype=np.uint8)
        ib_arr[3:13, 3:13] = (224, 48, 40, 255)
        ib_im = add_outer_outline(Image.fromarray(ib_arr, "RGBA"))
        ib_a = np.array(ib_im)
        ib_a[7, 7] = (0, 0, 0, 255)
        ib_in = self.tmp / "ib_bad.png"
        ib_out = self.tmp / "ib_fixed.png"
        Image.fromarray(ib_a, "RGBA").save(ib_in)
        p_ib = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "lint", str(ib_in), "--palette", "nes_crimson_hero", "--check-interior-black", "--fix", "--out", str(ib_out)],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p_ib.returncode, 0, p_ib.stdout + p_ib.stderr)
        d_ib = json.loads(p_ib.stdout)
        self.assertTrue(d_ib["pass"])
        self.assertEqual(d_ib["fixed"]["interior_black_fixed"], 1)

        at_dir = self.tmp / "cli_autotile"
        p14 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "autotile", "brick", "--palette", "nes_cobalt_brick", "--layout", "blob16", "--out-dir", str(at_dir)],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertTrue(json.loads(p14.stdout)["pass"])

        ase_file = self.tmp / "hero.aseprite"
        subprocess.run(
            [sys.executable, "-m", "mode8.cli", "aseprite", "export", str(anim_dir), "--out", str(ase_file), "--palette", "nes_crimson_hero"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        ase_imp_dir = self.tmp / "ase_imp"
        p15 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "aseprite", "import", str(ase_file), "--out-dir", str(ase_imp_dir)],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(len(json.loads(p15.stdout)["files"]), len(idle_walk))  # one PNG per exported frame

        cast_manifest = self.tmp / "cast.json"
        cast_manifest.write_text(json.dumps({
            "palette": "nes_crimson_hero",
            "members": [{"name": "hero", "archetype": "knight_right", "prompt": "pixel knight"}],
        }))
        p16 = subprocess.run(
            [sys.executable, "-m", "mode8.cli", "cast", str(cast_manifest), "--out-dir", str(self.tmp / "cast_out"), "--dry-run"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertTrue(json.loads(p16.stdout)["dry_run"])


def _body_frame(dx: int = 0, dy: int = 0, leg: int = 0, size: tuple[int, int] = (20, 24)) -> Image.Image:
    """Synthetic 1x walker: 6x14 body plus two legs; `leg` swings the feet apart by +/- px."""
    a = np.zeros((size[1], size[0], 4), dtype=np.uint8)
    x0, y0 = 7 + dx, 4 + dy
    a[y0:y0 + 14, x0:x0 + 6] = (180, 40, 40, 255)
    a[y0 + 14:y0 + 18, x0 - leg:x0 - leg + 2] = (40, 40, 180, 255)
    a[y0 + 14:y0 + 18, x0 + 4 + leg:x0 + 6 + leg] = (40, 40, 180, 255)
    return Image.fromarray(a, "RGBA")


class TestAnimationStability(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, d: Path, frames: dict[str, Image.Image]) -> Path:
        d.mkdir(parents=True, exist_ok=True)
        for name, im in frames.items():
            im.save(d / f"{name}.png")
        return d

    def test_stable_walk_cycle_passes(self) -> None:
        frames = {"walk_0": _body_frame(leg=0), "walk_1": _body_frame(leg=1),
                  "walk_2": _body_frame(leg=0), "walk_3": _body_frame(leg=-1)}
        rep = check_animation_stability(frames)
        self.assertTrue(rep["pass"], rep["issues"])
        self.assertEqual(rep["reference"], "walk_0")
        self.assertEqual(rep["frame_count"], 4)
        self.assertEqual((rep["max_abs_foot_drift"], rep["max_abs_center_drift"]), (0, 0.0))
        self.assertEqual(rep["empty_frames"], [])
        ref = rep["frames"][0]
        self.assertTrue(ref["is_reference"])
        self.assertEqual(ref["bbox"], [7, 4, 12, 21])
        self.assertEqual((ref["width"], ref["height"], ref["foot_y"], ref["cx"]), (6, 18, 21, 9.5))
        self.assertEqual(ref["pixels"], 6 * 14 + 2 * 2 * 4)
        self.assertEqual(rep["frames"][1]["bbox_size_delta"], [2, 0])
        for row in rep["frames"]:
            self.assertEqual(row["suggested_offset"], [0, 0])
        json.dumps(rep)  # JSON-serializable

    def test_real_rig_walk_cycle_is_foot_planted(self) -> None:
        master = self.tmp / "hero.png"
        make_draft("knight_right", str(master))  # BC10: 64x72
        res = animate_sprite(str(master), "humanoid", str(self.tmp / "frames"), frames_filter=["idle", "walk"])
        rep = check_animation_stability(res["frames"])
        # limits scale with the frame height (2 / 4 px at 36 px -> 4 / 8 px at 72 px)
        self.assertEqual((rep["max_foot_drift_allowed"], rep["max_bbox_jitter_allowed"]), (4, 8))
        self.assertTrue(rep["pass"], rep["issues"])
        self.assertTrue(rep["reference"].endswith("_idle"))
        self.assertEqual(rep["frames"][0]["name"], rep["reference"])
        # Every humanoid archetype keeps its feet planted and its body centered through the walk. (The staff-
        # carrying humanoid_right stride also widens the bbox by 11 px at 64x72: rig motion, T2 round 2.)
        for arch in ("humanoid_right", "adventurer_right", "knight_left"):
            with self.subTest(archetype=arch):
                m = self.tmp / f"{arch}.png"
                make_draft(arch, str(m))
                res = animate_sprite(str(m), "humanoid", str(self.tmp / arch), frames_filter=["idle", "walk"])
                rep = check_animation_stability(res["frames"])
                planted = [i for i in rep["issues"] if i["kind"] in ("foot_drift", "center_drift", "empty")]
                self.assertEqual(planted, [], rep["issues"])
                self.assertLessEqual(rep["max_abs_foot_drift"], 1)  # feet stay within a pixel

    def test_shifted_frame_reports_exact_drift_and_offset(self) -> None:
        d = self._write(self.tmp / "walk", {
            "walk_0": _body_frame(), "walk_1": _body_frame(dx=3, dy=-4), "walk_10": _body_frame(),
            "walk_2": _body_frame(), "idle": _body_frame(dx=1),
        })
        rep = check_animation_stability(d)
        self.assertFalse(rep["pass"])
        self.assertEqual([f["name"] for f in rep["frames"]], ["idle", "walk_0", "walk_1", "walk_2", "walk_10"])
        self.assertEqual(rep["reference"], "idle")
        by = {f["name"]: f for f in rep["frames"]}
        shifted = by["walk_1"]
        self.assertEqual(shifted["foot_drift_y"], -4)
        self.assertEqual(shifted["center_drift_x"], 2.0)
        self.assertEqual(shifted["bbox_size_delta"], [0, 0])
        self.assertEqual(shifted["suggested_offset"], [-2, 4])
        self.assertEqual(by["walk_0"]["suggested_offset"], [1, 0])
        self.assertEqual(by["walk_0"]["center_drift_x"], -1.0)
        self.assertEqual(rep["max_abs_foot_drift"], 4)
        self.assertEqual(rep["max_abs_center_drift"], 2.0)
        self.assertEqual([(i["frame"], i["kind"], i["value"]) for i in rep["issues"]], [("walk_1", "foot_drift", -4)])
        self.assertTrue(shifted["file"].endswith("walk_1.png"))
        # Applying the suggested offset re-plants the frame exactly onto the reference.
        dx, dy = shifted["suggested_offset"]
        with Image.open(d / "walk_1.png") as im:
            fixed = Image.new("RGBA", im.size, (0, 0, 0, 0))
            fixed.alpha_composite(im.convert("RGBA"), (dx, dy))
        again = check_animation_stability({"idle": _body_frame(dx=1), "walk_1": fixed})
        self.assertTrue(again["pass"], again["issues"])
        self.assertEqual(again["frames"][1]["suggested_offset"], [0, 0])
        # Looser thresholds accept the same drift.
        self.assertTrue(check_animation_stability(d, max_foot_drift=4, max_bbox_jitter=4)["pass"])

    def test_empty_frame_and_bbox_jitter_flagged(self) -> None:
        frames = {"a": _body_frame(), "blank": Image.new("RGBA", (20, 24)), "b": _body_frame(leg=3),
                  "c": _body_frame(dx=6)}
        rep = check_animation_stability(frames, max_foot_drift=2, max_bbox_jitter=4)
        self.assertFalse(rep["pass"])
        self.assertEqual(rep["empty_frames"], ["blank"])
        blank = rep["frames"][1]
        self.assertIsNone(blank["bbox"])
        self.assertIsNone(blank["suggested_offset"])
        kinds = {(i["frame"], i["kind"]) for i in rep["issues"]}
        self.assertEqual(kinds, {("blank", "empty"), ("b", "bbox_jitter"), ("c", "center_drift")})
        self.assertEqual(rep["frames"][2]["bbox_size_delta"], [6, 0])
        with self.assertRaises(ValueError):
            check_animation_stability({})
        with self.assertRaises(NotFoundError):
            check_animation_stability(self.tmp / "missing")

    def test_all_empty_frames_have_no_reference(self) -> None:
        rep = check_animation_stability({"x": Image.new("RGBA", (4, 4)), "y": Image.new("RGBA", (4, 4))})
        self.assertIsNone(rep["reference"])
        self.assertEqual(rep["empty_frames"], ["x", "y"])
        self.assertFalse(rep["pass"])

    def test_verify_assets_and_run_verify_check_anim(self) -> None:
        root = self.tmp / "assets"
        self._write(root / "hero", {"idle": _body_frame(size=(20, 32)), "walk_0": _body_frame(leg=1, size=(20, 32)),
                                    "walk_1": _body_frame(dy=3, size=(20, 32))})
        self._write(root / "slime", {"idle": _body_frame(), "bounce": _body_frame(leg=1)})
        self._write(root, {"lone": _body_frame()})
        plain = verify_assets(root, recursive=True)
        self.assertNotIn("animations", plain)  # opt-in only: default report unchanged
        rep = verify_assets(root, recursive=True, check_anim=True)
        self.assertEqual(set(rep["animations"]), {"hero", "slime"})  # single-frame folders are skipped
        self.assertFalse(rep["animations"]["hero"]["pass"])
        self.assertTrue(rep["animations"]["slime"]["pass"])
        self.assertFalse(rep["animation_pass"])
        self.assertEqual(rep["animations"]["hero"]["issues"][0]["frame"], "walk_1")
        loose = verify_assets(root, recursive=True, check_anim=True, max_foot_drift=3)
        self.assertTrue(loose["animation_pass"])
        excl = verify_assets(root, recursive=True, check_anim=True, exclude=["hero/walk_1.png"])
        self.assertTrue(excl["animation_pass"])

        hero = root / "hero"
        # A flat frame folder is only grouped as one animation when the caller opts in.
        # Comparing nothing is an InputError naming include_root (1.0.1 fix; it used to pass with a warning).
        with self.assertRaises(InputError) as ctx:
            run_verify(assets_dir=hero, check_anim=True)
        self.assertEqual(ctx.exception.extra["param"], "include_root")
        combined = run_verify(assets_dir=hero, check_anim=True, include_root=True)
        self.assertTrue(combined["assets_pass"])
        self.assertFalse(combined["animation_pass"])
        self.assertFalse(combined["pass"])
        self.assertIn(".", combined["animations"])
        self.assertNotIn("animations", run_verify(assets_dir=hero))
        self.assertTrue(run_verify(assets_dir=hero)["pass"])

    def test_check_anim_skips_unrelated_root_sprites_and_finds_subdirs(self) -> None:
        root = self.tmp / "assets"
        tree = np.zeros((32, 16, 4), dtype=np.uint8)
        tree[2:30, 4:12] = (40, 140, 40, 255)
        castle = np.zeros((20, 40, 4), dtype=np.uint8)
        castle[6:20, 2:38] = (120, 120, 140, 255)
        self._write(root, {"tree": Image.fromarray(tree, "RGBA"), "castle": Image.fromarray(castle, "RGBA")})
        self._write(root / "hero_walk", {"w0": _body_frame(), "w1": _body_frame(leg=1), "w2": _body_frame(leg=2)})
        self._write(root / "chars" / "slime_hop", {"h0": _body_frame(size=(20, 32)), "h1": _body_frame(dy=5, size=(20, 32))})
        # Non-recursive lint still discovers nested frame folders for the animation gate.
        rep = verify_assets(root, check_anim=True)
        self.assertEqual(rep["assets_checked"], 2)
        self.assertEqual(set(rep["animations"]), {"hero_walk", "chars/slime_hop"})
        self.assertNotIn(".", rep["animations"])
        self.assertTrue(rep["animations"]["hero_walk"]["pass"])
        self.assertFalse(rep["animations"]["chars/slime_hop"]["pass"])
        self.assertFalse(rep["animation_pass"])
        excl = verify_assets(root, check_anim=True, exclude=["chars/*"])
        self.assertEqual(set(excl["animations"]), {"hero_walk"})
        self.assertTrue(excl["animation_pass"])
        both = verify_assets(root, check_anim=True, include_root=True, exclude=["chars/*"])
        self.assertIn(".", both["animations"])
        self.assertFalse(both["animations"]["."]["pass"])  # tree + castle are not one animation

    def test_cli_verify_anim_thresholds(self) -> None:
        import contextlib
        import io

        root = self.tmp / "assets"
        self._write(root / "hop", {"h0": _body_frame(size=(20, 32)), "h1": _body_frame(dy=3, size=(20, 32))})

        def run(*extra: str) -> tuple[int, dict]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["verify", "--assets-dir", str(root), "--check-anim", *extra])
            return code, json.loads(buf.getvalue().strip().splitlines()[-1])

        code, res = run()
        self.assertEqual(code, 1)
        self.assertFalse(res["animations"]["hop"]["pass"])
        code, res = run("--max-foot-drift", "3")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["animations"]["hop"]["max_foot_drift_allowed"], 3)
        code, res = run("--max-foot-drift", "3", "--max-bbox-jitter", "0")
        self.assertEqual(res["animations"]["hop"]["max_bbox_jitter_allowed"], 0)


class TestProjectOpNames(unittest.TestCase):
    def test_save_master_rejects_reserved_and_invalid_ops(self) -> None:
        from mode8.project import Mode8Project, _Txn, init_project, validate_op

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            init_project(root, name="ops")
            project = Mode8Project(root)
            project.create_asset("hero", size=(8, 8), actor="human")
            im = Image.new("RGBA", (8, 8), (200, 30, 30, 255))
            n = len(project.history("hero"))
            for bad in ("undo", "redo", "", "../x", "a b", "_lead", "x" * 65, "op\n", None, 5):
                with self.subTest(op=bad), self.assertRaises(ValueError):
                    project.save_master("hero", im, actor="human", op=bad)
            with self.assertRaises(ValueError):
                _Txn(project, "hero", "human", "undo")
            self.assertEqual(len(project.history("hero")), n)
            self.assertEqual(validate_op("undo", allow_reserved=True), "undo")
            project.save_master("hero", im, actor="human", op="studio.edit-2")
            self.assertEqual(project.history("hero")[-1]["op"], "studio.edit-2")
            project.undo("hero")
            project.redo("hero")
            self.assertEqual([e["op"] for e in project.history("hero")][-2:], ["undo", "redo"])
            self.assertTrue(project.can_undo("hero"))


if __name__ == "__main__":
    unittest.main()
