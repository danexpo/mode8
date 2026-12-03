"""Offline tests for mode8.parts (painted part-label rigs, auto-rig proposals, pixel pinning) and
mode8.inpaint (masked region regeneration, style-locked cast batching).

A real local `http.server` instance stands in for ComfyUI so the full HTTP round-trip (upload,
queue, history polling, image download) is exercised without a GPU. Its renderer can recolor the
uploaded draft so regenerated regions are observable.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from timeouts import TimeLimitMixin  # noqa: E402
from mode8 import gen, inpaint, parts  # noqa: E402
from mode8.anim import RIG_ANIMATIONS, RIGS, _strip_outline
from mode8.drafts import make_draft, make_draft_image
from mode8.lint import add_outer_outline, lint_image
from mode8.pixelize import load_palette_set

REPO_ROOT = Path(__file__).resolve().parent.parent
CRIMSON = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")  # BC12: artkit/ is gone
KEY = (255, 0, 255)


def _colors(im: Image.Image) -> set[tuple[int, int, int]]:
    arr = np.asarray(im.convert("RGBA"))
    return {tuple(int(v) for v in c) for c in arr[..., :3][arr[..., 3] >= 128].reshape(-1, 3)}


def _master(archetype: str = "knight_right") -> Image.Image:
    return add_outer_outline(make_draft_image(archetype, CRIMSON))


class MockComfy:
    """Minimal ComfyUI API: /system_stats /upload/image /prompt /history/<id> /view."""

    def __init__(self, recolor: dict[tuple[int, int, int], tuple[int, int, int]] | None = None) -> None:
        self.lock = threading.Lock()
        self.prompts: dict[str, dict] = {}
        self.uploads: dict[str, bytes] = {}
        self.recolor = recolor or {}
        mc = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def _send(self, body: bytes, ctype: str = "application/json", code: int = 200) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj) -> None:
                self._send(json.dumps(obj).encode())

            def do_GET(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                if url.path == "/system_stats":
                    return self._json({"system": {"comfyui_version": "0.0-mock"}, "devices": []})
                if url.path.startswith("/history/"):
                    pid = url.path.rsplit("/", 1)[-1]
                    if pid not in mc.prompts:
                        return self._json({})
                    return self._json({pid: {
                        "status": {"status_str": "success"},
                        "outputs": {"save": {"images": [{"filename": f"{pid}.png", "subfolder": "", "type": "output"}]}},
                    }})
                if url.path == "/view":
                    pid = urllib.parse.parse_qs(url.query)["filename"][0][:-4]
                    return self._send(mc.render(mc.prompts[pid]), "image/png")
                return self._send(b"{}", code=404)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/upload/image":
                    start = body.index(b"\r\n\r\n") + 4
                    end = body.index(b"\r\n--", start)
                    with mc.lock:
                        name = f"upload_{len(mc.uploads)}.png"
                        mc.uploads[name] = body[start:end]
                    return self._json({"name": name, "subfolder": "", "type": "input"})
                if self.path == "/prompt":
                    graph = json.loads(body)["prompt"]
                    with mc.lock:
                        pid = f"p{len(mc.prompts)}"
                        mc.prompts[pid] = graph
                    return self._json({"prompt_id": pid, "number": len(mc.prompts)})
                return self._send(b"{}", code=404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def upload_image(self, name: str) -> Image.Image:
        return Image.open(io.BytesIO(self.uploads[name])).convert("RGB")

    def render(self, graph: dict) -> bytes:
        """Echo the uploaded draft canvas (the first LoadImage), applying the recolor table."""
        draft = next(n["inputs"]["image"] for n in graph.values() if n["class_type"] == "LoadImage")
        arr = np.array(self.upload_image(draft))
        out = arr.copy()
        for src, dst in self.recolor.items():
            out[(arr == src).all(axis=-1)] = dst
        buf = io.BytesIO()
        Image.fromarray(out, "RGB").save(buf, "PNG")
        return buf.getvalue()

    def graphs(self) -> list[dict]:
        return [self.prompts[f"p{i}"] for i in range(len(self.prompts))]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class _ComfyCase(TimeLimitMixin, _TmpCase):
    recolor: dict | None = None
    time_limit = 120  # a mock ComfyUI that never answers fails the test instead of hanging the suite

    def setUp(self) -> None:
        super().setUp()
        self.comfy = MockComfy(self.recolor)
        env = {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}
        env["COMFY_URL"] = self.comfy.url
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self.comfy.close()
        super().tearDown()


# ---------------------------------------------------------------------------
# Part-label maps
# ---------------------------------------------------------------------------

BUILTIN_CASES = (
    ("humanoid", "knight_right", "right"),
    ("humanoid", "humanoid_left", "left"),
    ("quadruped", "quadruped_left", "left"),
    ("quadruped", "quadruped_right", "right"),
    ("boss_quadruped", "boss_quadruped_left", "left"),
    ("flyer", "flyer", None),
    ("topdown", "topdown_hero", None),
    ("mech", "mech_right", "right"),
    ("mech", "mech_left", "left"),
    ("vehicle", "starfighter", None),
    ("blob", "slime", None),
)
# Painted parts rigs keep the Mode 8 1.0 frame sets (T2: the 6-frame cycles and the 4-frame idle are posed by
# `mode8.anim`'s keyframe rigs, not by painted parts); the blob is one part that settles 1px.
PARTS_FRAMES = {
    "humanoid": ["idle", "walk_0", "walk_1", "walk_2", "walk_3", "jump", "windup", "attack", "hurt"],
    "blob": ["idle", "idle_1"],
}


def _restricted_animations(rig: str, frames: list[str]) -> dict:
    """`RIG_ANIMATIONS[rig]` cut down to `frames` (same grouping, order, fps and loop)."""
    out = {}
    for name, anim in RIG_ANIMATIONS[rig].items():
        seq = [f for f in anim["frames"] if f in frames]
        if seq:
            out[name] = {"frames": seq, "fps": anim["fps"], "loop": anim["loop"]}
    return out


class TestDefaultPartsMap(unittest.TestCase):
    def test_all_builtin_rigs_label_every_opaque_pixel(self) -> None:
        for rig in RIGS:
            with self.subTest(rig=rig):
                arch = {"humanoid": "humanoid_right", "quadruped": "quadruped_left",
                        "boss_quadruped": "boss_quadruped_left", "flyer": "flyer",
                        "topdown": "topdown_hero", "mech": "mech_right", "vehicle": "starfighter",
                        "blob": "slime"}[rig]
                m = _master(arch)
                pm, legend = parts.default_parts_map(m, rig)
                self.assertEqual(pm.mode, "L")
                self.assertEqual(pm.size, m.size)
                arr = np.asarray(pm)
                opaque = np.asarray(m)[..., 3] >= 128
                self.assertTrue((arr[opaque] > 0).all(), "every opaque pixel needs a part id")
                self.assertTrue((arr[~opaque] == 0).all(), "background must stay 0")
                self.assertEqual(legend["rig"], rig)
                self.assertEqual(legend["name_to_id"], parts.builtin_part_ids(rig))
                self.assertEqual({v: k for k, v in legend["id_to_name"].items()}, legend["name_to_id"])
                self.assertEqual(set(legend["colors"]), set(legend["id_to_name"]))
                self.assertTrue(set(np.unique(arr)) - {0} <= set(legend["id_to_name"]))
                if rig == "blob":  # T2: the blob squashes as one piece, so its painted map is one part
                    self.assertEqual(legend["name_to_id"], {"body": 1})
                    self.assertEqual(set(np.unique(arr)) - {0}, {1})
                else:
                    self.assertGreaterEqual(len(set(np.unique(arr)) - {0}), 2)

    def test_new_rigs_share_bands_with_anim_and_mirror(self) -> None:
        from mode8.anim import BAND_RIGS

        self.assertEqual(len(RIGS), 8)  # round 2 (T2) adds `blob`
        for rig in ("topdown", "mech", "vehicle"):
            spec = parts.builtin_parts_rig_spec(rig)
            self.assertEqual(spec["frames"], BAND_RIGS[rig]["frames"])
            # the anim rig's grouping and timing, restricted to the frames the band rig draws (T2: the
            # keyframe rigs pose 6-frame walks; the band rigs keep 4)
            anims = spec["animations"]
            self.assertEqual({a: {k: v for k, v in d.items() if k != "durations"} for a, d in anims.items()},
                             _restricted_animations(rig, list(spec["frames"])))
            for name, anim in anims.items():
                if "durations" in anim:  # ticks, when kept, are the anim rig's for that same sequence
                    self.assertEqual(anim["frames"], RIG_ANIMATIONS[rig][name]["frames"], f"{rig}/{name}")
                    self.assertEqual(anim["durations"], RIG_ANIMATIONS[rig][name]["durations"], f"{rig}/{name}")
            self.assertEqual(sorted(f for a in anims.values() for f in a["frames"]), sorted(spec["frames"]))
            self.assertEqual(spec.get("facing_free", False), rig != "mech")
        self.assertEqual(parts.builtin_parts_rig_spec("topdown")["animations"]["walk"],
                         {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 10, "loop": True})
        m = _master("mech_right")
        right, _ = parts.default_parts_map(m, "mech", "right")
        left, _ = parts.default_parts_map(m.transpose(Image.FLIP_LEFT_RIGHT), "mech", "left")
        np.testing.assert_array_equal(np.asarray(right)[:, ::-1], np.asarray(left))

    def test_facing_mirrors_the_bands(self) -> None:
        m = _master("humanoid_right")
        right, _ = parts.default_parts_map(m, "humanoid", "right")
        left, _ = parts.default_parts_map(m.transpose(Image.FLIP_LEFT_RIGHT), "humanoid", "left")
        np.testing.assert_array_equal(np.asarray(right)[:, ::-1], np.asarray(left))

    def test_unknown_rig_and_bad_facing(self) -> None:
        with self.assertRaises(ValueError):
            parts.default_parts_map(_master(), "dragon")
        with self.assertRaises(ValueError):
            parts.default_parts_map(_master(), "humanoid", "up")

    def test_overlay_and_save_roundtrip(self) -> None:
        m = _master()
        pm, legend = parts.default_parts_map(m, "humanoid")
        ov = parts.render_parts_overlay(pm, legend)
        self.assertEqual(ov.mode, "RGBA")
        oa = np.asarray(ov)
        lab = np.asarray(pm)
        self.assertTrue((oa[lab == 0, 3] == 0).all())
        self.assertTrue((oa[lab > 0, 3] == 160).all())
        for pid, rgb in legend["colors"].items():
            self.assertTrue((oa[lab == pid, :3] == rgb).all())
        with tempfile.TemporaryDirectory() as td:
            info = parts.save_parts_map(pm, os.path.join(td, "parts.png"), legend)
            np.testing.assert_array_equal(parts.parts_array(info["parts_map"]), lab)
            with open(info["legend"], encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["name_to_id"], legend["name_to_id"])
        # indexed (P) maps use the palette index as the id
        np.testing.assert_array_equal(parts.parts_array(pm.convert("P")), lab)


class TestRenderPartsRig(unittest.TestCase):
    def _check_frames(self, master: Image.Image, frames: dict[str, Image.Image]) -> None:
        allowed = _colors(master) | {(0, 0, 0)}
        for name, f in frames.items():
            arr = np.asarray(f)
            self.assertEqual(f.size, master.size, name)
            self.assertTrue(set(np.unique(arr[..., 3])) <= {0, 255}, f"{name}: alpha must be binary")
            self.assertTrue(_colors(f) <= allowed, f"{name}: palette boiling {_colors(f) - allowed}")
            self.assertTrue(lint_image(f, palette=allowed)["pass"], name)

    def test_builtin_rigs_zero_boiling_frames(self) -> None:
        for rig, arch, facing in BUILTIN_CASES:
            with self.subTest(rig=rig, arch=arch):
                m = _master(arch)
                pm, _ = parts.default_parts_map(m, rig, facing or "right")
                frames, meta = parts.render_parts_rig(m, pm, rig, facing=facing)
                spec = parts.builtin_parts_rig_spec(rig)
                self.assertEqual(list(frames), list(spec["frames"]))
                self.assertEqual(list(frames), [f for a in spec["animations"].values() for f in a["frames"]])
                if rig in PARTS_FRAMES:
                    self.assertEqual(list(frames), PARTS_FRAMES[rig])
                self.assertEqual(meta["animations"], spec["animations"])
                self.assertEqual({a: {k: v for k, v in d.items() if k != "durations"}
                                  for a, d in meta["animations"].items()},
                                 _restricted_animations(rig, list(frames)))
                for name, f in frames.items():
                    lint = lint_image(f, size=m.size, palette=CRIMSON)
                    self.assertTrue(lint["pass"], f"{rig}/{name}: {lint['errors']}")
                self._check_frames(m, frames)
                np.testing.assert_array_equal(np.asarray(frames["idle"]), np.asarray(m))
                self.assertTrue(meta["parts_rig"])
                self.assertEqual(meta["unlabeled_pixels"], 0)
                self.assertEqual(meta["fallback_parts"], [])
                moving = [k for k in frames if k != "idle" and not np.array_equal(np.asarray(frames[k]), np.asarray(m))]
                self.assertTrue(moving, "animation frames must differ from idle")

    def test_only_labelled_pixels_move(self) -> None:
        m = _master("knight_right")
        pm, legend = parts.default_parts_map(m, "humanoid")
        lab = np.asarray(pm).copy()
        lab[lab == legend["name_to_id"]["head"]] = legend["name_to_id"]["torso"]  # head rides with torso
        spec = {
            "name": "drop_test",
            "canonical_facing": "right",
            "part_ids": legend["name_to_id"],
            "frames": {
                "base": {"ops": [{"part": p} for p in parts.HUMANOID_PARTS]},
                "drop": {"ops": [{"part": p, "dy": 2 if p == "torso" else 0} for p in parts.HUMANOID_PARTS]},
            },
        }
        frames, meta = parts.render_parts_rig(m, Image.fromarray(lab, "L"), spec)
        self.assertEqual(meta["part_pixels"]["head"], 0)
        core = np.asarray(_strip_outline(m))
        drop = np.asarray(frames["drop"])
        torso = (lab == legend["name_to_id"]["torso"]) & (core[..., 3] >= 128)
        legs = np.isin(lab, [legend["name_to_id"]["leg_l"], legend["name_to_id"]["leg_r"]]) & (core[..., 3] >= 128)
        ys, xs = np.nonzero(torso)
        ok = ys + 2 < m.height - 1
        # every torso pixel moved exactly 2px down (unless covered by the front limb drawn later)
        limb = lab == legend["name_to_id"]["front_limb"]
        sel = ok & ~limb[np.minimum(ys + 2, m.height - 1), xs]
        np.testing.assert_array_equal(drop[ys[sel] + 2, xs[sel]], core[ys[sel], xs[sel]])
        # leg pixels not overdrawn by the torso stay put
        moved_to = np.zeros_like(torso)
        moved_to[ys[ok] + 2, xs[ok]] = True
        keep = legs & ~moved_to
        np.testing.assert_array_equal(drop[keep], core[keep])

    def test_box_fallback_frames_filter_and_flip(self) -> None:
        m = _master("knight_right")
        empty = Image.new("L", m.size, 0)
        spec = {
            "name": "boxes",
            "canonical_facing": "right",
            "part_ids": {"body": 1, "legs": 2},
            "parts": {"body": {"box": [0.0, 0.0, 1.0, 0.69]}, "legs": {"box": [0.0, 0.69, 1.0, 1.0], "pivot_y": 0.69}},
            "frames": {
                "idle": {"ops": [{"part": "legs"}, {"part": "body"}]},
                "step": {"ops": [{"part": "legs", "shear_x": 0.3}, {"part": "body", "dy": -1}]},
            },
        }
        frames, meta = parts.render_parts_rig(m, empty, spec)
        self.assertEqual(sorted(meta["fallback_parts"]), ["body", "legs"])
        np.testing.assert_array_equal(np.asarray(frames["idle"]), np.asarray(m))
        only, meta2 = parts.render_parts_rig(m, empty, spec, frames_filter=["step"])
        self.assertEqual(list(only), ["step"])
        self.assertEqual(meta2["frames"], ["step"])
        # rendering facing left == mirror of rendering the mirrored master facing right
        mirrored = m.transpose(Image.FLIP_LEFT_RIGHT)
        left, meta3 = parts.render_parts_rig(mirrored, empty, spec, facing="left")
        self.assertEqual(meta3["facing"], "left")
        np.testing.assert_array_equal(np.asarray(left["step"])[:, ::-1], np.asarray(frames["step"]))

    def test_validation_errors(self) -> None:
        m = _master()
        pm, _ = parts.default_parts_map(m, "humanoid")
        with self.assertRaises(ValueError):
            parts.render_parts_rig(m, pm, {"name": "x", "frames": {"idle": {"ops": [{"part": "a"}]}}})
        with self.assertRaises(ValueError):  # unknown op part
            parts.render_parts_rig(m, pm, {"part_ids": {"a": 1}, "frames": {"idle": {"ops": [{"part": "b"}]}}})
        with self.assertRaises(ValueError):  # size mismatch
            parts.render_parts_rig(m, Image.new("L", (8, 8)), "humanoid")
        with self.assertRaises(ValueError):  # part id out of range
            parts.render_parts_rig(m, pm, {"part_ids": {"a": 300}, "frames": {"idle": {"ops": [{"part": "a"}]}}})
        with self.assertRaises(ValueError):  # empty frame
            parts.render_parts_rig(m, Image.new("L", m.size, 0),
                                   {"part_ids": {"a": 1}, "frames": {"idle": {"ops": [{"part": "a"}]}}})

    def test_quadruped_and_boss_seams_seal_without_black_bar_or_false_bridging(self) -> None:
        from PIL import ImageDraw

        # Dog-like quadruped (64x48) whose solid belly crosses the y=0.61*48=29 split while its
        # four legs stand apart below the belly. Before seam sealing, run_0 shifted torso dy=-1
        # against leg_fr/leg_br dy=0, opening a 1px crack across the belly that _ink turned black.
        dog = Image.new("RGBA", (64, 48), (0, 0, 0, 0))
        d = ImageDraw.Draw(dog)
        d.rectangle([10, 14, 48, 32], fill=(160, 175, 200, 255))
        d.rectangle([42, 4, 58, 22], fill=(180, 195, 215, 255))
        for x0, x1 in [(12, 18), (22, 28), (34, 40), (43, 49)]:
            d.rectangle([x0, 30, x1, 44], fill=(190, 130, 95, 255))
        dog = add_outer_outline(dog, (0, 0, 0))

        pm, _ = parts.default_parts_map(dog, "quadruped", "right")
        frames, _ = parts.render_parts_rig(dog, pm, "quadruped", facing="right")
        split = int(round(0.61 * dog.height))
        allowed = _colors(dog) | {(0, 0, 0)}
        for fname, im in frames.items():
            arr = np.asarray(im)
            self.assertTrue(_colors(im) <= allowed, fname)
            black = (arr[..., 3] >= 128) & (arr[..., 0] == 0) & (arr[..., 1] == 0) & (arr[..., 2] == 0)
            # Zero black outline bar across the mid-belly seam band
            self.assertEqual(int(black[split - 2:split + 1, 14:46].sum()), 0, f"{fname} got belly black bar")
        # Open air between front and hind paws on run_0 stays transparent (never falsely bridged)
        run0 = np.asarray(frames["run_0"])
        self.assertEqual(int((run0[41, 29:33, 3] >= 128).sum()), 0, "run_0 falsely bridged open air between legs")
        # Facing mirror symmetry stays exact
        mirrored = dog.transpose(Image.FLIP_LEFT_RIGHT)
        pm_l, _ = parts.default_parts_map(mirrored, "quadruped", "left")
        frames_l, _ = parts.render_parts_rig(mirrored, pm_l, "quadruped", facing="left")
        for fname in frames:
            np.testing.assert_array_equal(np.asarray(frames_l[fname])[:, ::-1], np.asarray(frames[fname]), fname)

        # boss_quadruped `cast` lifts torso dy=-2 against stationary rear legs (2px vertical crack)
        boss_pm, _ = parts.default_parts_map(dog, "boss_quadruped", "right")
        boss_frames, _ = parts.render_parts_rig(dog, boss_pm, "boss_quadruped", facing="right")
        boss_split = int(round(0.65 * dog.height))
        cast = np.asarray(boss_frames["cast"])
        cast_black = (cast[..., 3] >= 128) & (cast[..., 0] == 0) & (cast[..., 1] == 0) & (cast[..., 2] == 0)
        self.assertEqual(int(cast_black[boss_split - 3:boss_split, 14:32].sum()), 0, "boss cast got 2px belly crack")

    def test_custom_rig_seals_joint_crack_without_filling_idle_pockets(self) -> None:
        from PIL import ImageDraw
        from mode8.anim import animate_image

        im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle([6, 6, 25, 25], fill=(120, 150, 210, 255))
        # Pre-existing 1px pocket inside the master on the seam row
        im.putpixel((25, 16), (0, 0, 0, 0))
        master = add_outer_outline(im, (0, 0, 0))
        spec = {
            "name": "split_lift",
            "canonical_facing": "right",
            "parts": {
                "top": {"box": [0.0, 0.0, 1.0, 0.5]},
                "bot": {"box": [0.0, 0.5, 1.0, 1.0]},
            },
            "frames": {
                "idle": {"ops": [{"part": "bot"}, {"part": "top"}]},
                "lift1": {"ops": [{"part": "bot"}, {"part": "top", "dy": -1}]},
                "lift2": {"ops": [{"part": "bot"}, {"part": "top", "dy": -2}]},
            },
        }
        frames, _ = animate_image(master, None, rig_spec=spec)
        np.testing.assert_array_equal(np.asarray(frames["idle"]), np.asarray(master))
        for fname in ("lift1", "lift2"):
            arr = np.asarray(frames[fname])
            black = (arr[..., 3] >= 128) & (arr[..., 0] == 0) & (arr[..., 1] == 0) & (arr[..., 2] == 0)
            self.assertEqual(int(black[13:18, 8:23].sum()), 0, f"{fname} got horizontal black seam bar")

    def test_render_parts_rig_preserves_non_black_master_outline(self) -> None:
        from PIL import ImageDraw

        navy = (16, 24, 56)
        im = Image.new("RGBA", (48, 40), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle([8, 10, 38, 26], fill=(160, 175, 200, 255))
        d.rectangle([10, 24, 16, 36], fill=(190, 130, 95, 255))
        d.rectangle([30, 24, 36, 36], fill=(190, 130, 95, 255))
        master = add_outer_outline(im, navy)
        pm, _ = parts.default_parts_map(master, "quadruped", "right")
        frames, _ = parts.render_parts_rig(master, pm, "quadruped", facing="right")
        np.testing.assert_array_equal(np.asarray(frames["idle"]), np.asarray(master))
        for fname, frame in frames.items():
            cols = _colors(frame)
            self.assertNotIn((0, 0, 0), cols, f"{fname} injected #000000 over navy outline")
            self.assertIn(navy, cols, fname)
        # _INK must reset cleanly so a subsequent unoutlined sprite still gets a #000000 outline
        draft = make_draft_image("quadruped_right", CRIMSON)
        pm2, _ = parts.default_parts_map(draft, "quadruped", "right")
        frames2, _ = parts.render_parts_rig(draft, pm2, "quadruped", facing="right")
        self.assertIn((0, 0, 0), _colors(frames2["idle"]))


class TestProposeParts(unittest.TestCase):
    def _check(self, draft: Image.Image, facing: str = "right") -> tuple[np.ndarray, dict]:
        pm, legend = parts.propose_parts_from_draft(draft, facing=facing)
        lab = np.asarray(pm)
        opaque = np.asarray(draft.convert("RGBA"))[..., 3] >= 128
        self.assertEqual(pm.mode, "L")
        self.assertTrue((lab[opaque] > 0).all(), "every opaque draft pixel gets a part")
        self.assertTrue((lab[~opaque] == 0).all())
        self.assertTrue(set(legend["name_to_id"]) <= set(parts.HUMANOID_PARTS))
        self.assertEqual(set(np.unique(lab)) - {0}, set(legend["id_to_name"]))
        self.assertEqual(sum(legend["pixel_counts"].values()), int(opaque.sum()))
        frames, meta = parts.render_parts_rig(draft, pm, legend["rig_spec"], facing=facing)
        allowed = _colors(draft) | {(0, 0, 0)}
        for f in frames.values():
            self.assertTrue(_colors(f) <= allowed)
            self.assertTrue(set(np.unique(np.asarray(f)[..., 3])) <= {0, 255})
        self.assertEqual(meta["unlabeled_pixels"], 0)
        return lab, legend

    def test_knight_right_gets_named_parts(self) -> None:
        draft = make_draft_image("knight_right", CRIMSON)
        lab, legend = self._check(draft)
        ids = legend["name_to_id"]
        for name in ("head", "torso", "leg_l", "leg_r", "front_limb"):
            self.assertIn(name, ids)
        ys_head = np.nonzero(lab == ids["head"])[0]
        ys_legs = np.nonzero(np.isin(lab, [ids["leg_l"], ids["leg_r"]]))[0]
        self.assertLess(ys_head.mean(), ys_legs.mean())
        xs_l = np.nonzero(lab == ids["leg_l"])[1]
        xs_r = np.nonzero(lab == ids["leg_r"])[1]
        self.assertLess(xs_l.mean(), xs_r.mean())
        # the sword hand held out in front is the front limb (BC10's 64x72 knight: fist + crossguard at
        # rows 28-34; the forward-most pixel of each of those rows belongs to it)
        self.assertEqual(lab[30, 49], ids["front_limb"])
        alpha = np.asarray(draft)[..., 3] >= 128
        for y in range(28, 35):
            front = int(np.flatnonzero(alpha[y])[-1])
            self.assertEqual(lab[y, front], ids["front_limb"], y)
        # part boundaries follow painted colors: each color region of the visor is one part
        self.assertEqual(len({int(lab[9, x]) for x in range(26, 32)}), 1)

    def test_knight_left_mirrors_knight_right(self) -> None:
        right, _ = parts.propose_parts_from_draft(make_draft_image("knight_right", CRIMSON), "right")
        lab, _ = self._check(make_draft_image("knight_left", CRIMSON), "left")
        np.testing.assert_array_equal(np.asarray(right)[:, ::-1], lab)

    def test_slime_blob_and_outlined_master(self) -> None:
        draft = make_draft_image("slime", CRIMSON)
        lab, legend = self._check(draft)
        self.assertIn("head", legend["name_to_id"])
        self.assertGreaterEqual(len(legend["name_to_id"]), 3)
        lab2, _ = self._check(add_outer_outline(draft))  # outline ring is labelled by its neighbours
        core = np.asarray(draft)[..., 3] >= 128
        np.testing.assert_array_equal(lab2[core], lab[core])

    def test_empty_draft(self) -> None:
        pm, legend = parts.propose_parts_from_draft(Image.new("RGBA", (8, 8)))
        self.assertFalse(np.asarray(pm).any())
        self.assertEqual(legend["name_to_id"], {})


# ---------------------------------------------------------------------------
# Pixel provenance & pinning
# ---------------------------------------------------------------------------

class TestPinning(unittest.TestCase):
    def test_diff_merge_and_reapply_survives_regeneration(self) -> None:
        before = _master()
        after = before.copy()
        px = after.load()
        painted = [(15, 15), (16, 15), (17, 16), (5, 5)]  # (5, 5) was transparent: hand-painted onto air
        for x, y in painted:
            px[x, y] = (248, 212, 76, 255)
        pins = parts.pin_mask_from_diff(before, after)
        self.assertEqual(pins.mode, "RGBA")
        pa = np.asarray(pins)
        got = {(int(x), int(y)) for y, x in zip(*np.nonzero(pa[..., 3] >= 128))}
        self.assertEqual(got, set(painted))
        self.assertTrue((pa[pa[..., 3] >= 128] == 255).all())

        # transparent pixels with different RGB do not count as a change
        b2 = np.array(before)
        b2[0, 0] = (12, 34, 56, 0)
        self.assertFalse(np.asarray(parts.pin_mask_from_diff(before, Image.fromarray(b2, "RGBA")))[..., 3].any())

        # merging with existing pins keeps both sets
        later = after.copy()
        later.load()[20, 30] = (52, 60, 92, 255)
        merged = np.asarray(parts.pin_mask_from_diff(after, later, existing_pins=pins))
        merged_set = {(int(x), int(y)) for y, x in zip(*np.nonzero(merged[..., 3] >= 128))}
        self.assertEqual(merged_set, set(painted) | {(20, 30)})

        # a "regeneration" that trashes everything still returns the hand-painted pixels
        regen = Image.new("RGBA", after.size, (124, 140, 176, 255))
        fixed = np.asarray(parts.apply_pinned_pixels(regen, after, pins))
        aa = np.asarray(after)
        for x, y in painted:
            self.assertEqual(tuple(fixed[y, x]), tuple(aa[y, x]))
        unpinned = pa[..., 3] < 128
        self.assertTrue((fixed[unpinned] == (124, 140, 176, 255)).all())

    def test_none_and_grayscale_pins_and_size_mismatch(self) -> None:
        m = _master()
        regen = Image.new("RGBA", m.size, (1, 2, 3, 255))
        np.testing.assert_array_equal(np.asarray(parts.apply_pinned_pixels(regen, m, None)), np.asarray(regen))
        gray = Image.new("L", m.size, 0)
        gray.putpixel((10, 10), 255)
        out = np.asarray(parts.apply_pinned_pixels(regen, m, gray))
        self.assertEqual(tuple(out[10, 10]), tuple(np.asarray(m)[10, 10]))
        self.assertEqual(int((out != np.asarray(regen)).any(axis=-1).sum()), 1)
        with self.assertRaises(ValueError):
            parts.pin_mask_from_diff(m, Image.new("RGBA", (4, 4)))
        with self.assertRaises(ValueError):
            parts.apply_pinned_pixels(regen, m, Image.new("L", (4, 4)))


# ---------------------------------------------------------------------------
# inpaint_region
# ---------------------------------------------------------------------------

def _knight_colors() -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """(most common knight color, the palette color the knight uses least) for the recoloring mock renderer.

    BC10's shaded knight blockout uses every one of nes_crimson_hero's 10 colors, so the target is the
    rarest other palette color (it stays observable: only source-colored pixels are recolored)."""
    core = make_draft_image("knight_right", CRIMSON)
    arr = np.asarray(core)
    px = [tuple(int(v) for v in c) for c in arr[..., :3][arr[..., 3] >= 128]]
    src = max(set(px), key=px.count)
    others = sorted(load_palette_set(CRIMSON) - {src})
    return src, min(others, key=px.count)


SRC_COLOR, DST_COLOR = _knight_colors()


class TestInpaintRegion(_ComfyCase):
    recolor = {SRC_COLOR: DST_COLOR}

    def setUp(self) -> None:
        super().setUp()
        self.master = _master("knight_right")
        self.master_p = self.tmp / "master.png"
        self.master.save(self.master_p)
        w, h = self.master.size
        y0, y1 = h * 10 // 36, h * 26 // 36  # the body band (rows 10..26 of the 1.0 32x36 knight, scaled)
        self.mask = Image.new("L", (w, h), 0)
        self.mask.paste(255, (0, y0, w, y1))  # regenerate the body band only
        m = np.asarray(self.master)
        self.src_in_mask = np.zeros((h, w), dtype=bool)
        self.src_in_mask[y0:y1] = (m[y0:y1, :, :3] == SRC_COLOR).all(axis=-1) & (m[y0:y1, :, 3] == 255)
        ys, xs = np.nonzero(self.src_in_mask)
        self.assertGreater(len(ys), 6)
        pins = np.zeros((h, w, 4), dtype=np.uint8)
        self.pinned = list(zip(xs[:4].tolist(), ys[:4].tolist()))
        for x, y in self.pinned:
            pins[y, x] = (255, 255, 255, 255)
        self.pins = Image.fromarray(pins, "RGBA")

    def test_region_pins_and_outside_untouched(self) -> None:
        out = self.tmp / "inpainted.png"
        sheet = self.tmp / "review.png"
        keep = self.tmp / "keep"
        events: list[dict] = []
        res = inpaint.inpaint_region(
            str(self.master_p), self.mask, "steel blue breastplate", CRIMSON, out_path=str(out),
            pin_mask=self.pins, n=2, seed=99, sheet_path=str(sheet), keep_candidates=str(keep),
            poll_interval=0.01, on_progress=events.append,
        )
        json.dumps(res)  # JSON-friendly
        self.assertEqual(res["seed"], 99)
        self.assertEqual(res["out"], str(out))
        self.assertEqual(res["masked_pixels"], int((np.asarray(self.mask) >= 128).sum()))
        self.assertEqual(res["pinned_pixels_in_mask"], 4)
        self.assertEqual(res["pinned_pixels_preserved"], 4)
        self.assertEqual(res["editable_pixels"], res["masked_pixels"] - 4)
        self.assertTrue(res["outside_mask_untouched"])
        self.assertEqual(len(res["candidates"]), 2)
        self.assertEqual([c["seed"] for c in res["candidates"]], [99, 100])
        self.assertTrue(res["pass"], res["lint_errors"])
        self.assertTrue(sheet.exists())
        with Image.open(sheet) as im:
            # ORIGINAL + MASK + 2 candidates, each at >= 2x (the sheet zoom adapts to the BC10 64x72 master)
            self.assertGreater(im.width, self.master.width * 2 * 4)
        self.assertTrue(all(Path(c["file"]).exists() for c in res["candidates"]))
        self.assertTrue(any(e["event"] == "composited" for e in events))

        got = np.asarray(Image.open(out).convert("RGBA"))
        orig = np.asarray(self.master)
        mask = np.asarray(self.mask) >= 128
        # 1. outside the mask: byte-identical
        np.testing.assert_array_equal(got[~mask], orig[~mask])
        # 2. pinned pixels: byte-identical (they keep the source color the model replaced)
        for x, y in self.pinned:
            self.assertEqual(tuple(got[y, x]), tuple(orig[y, x]))
            self.assertEqual(tuple(got[y, x, :3]), SRC_COLOR)
        # 3. mask minus pins: regenerated and still palette-locked
        editable = self.src_in_mask.copy()
        for x, y in self.pinned:
            editable[y, x] = False
        self.assertTrue((got[editable, :3] == DST_COLOR).all())
        self.assertEqual(res["changed_pixels"], int(editable.sum()))
        allowed = load_palette_set(CRIMSON) | {(0, 0, 0)}
        self.assertTrue(_colors(Image.fromarray(got, "RGBA")) <= allowed)
        self.assertTrue(set(np.unique(got[..., 3])) <= {0, 255})

    def test_no_pins_luminance_mask_and_return_image(self) -> None:
        res = inpaint.inpaint_region(self.master, self.mask, "p", CRIMSON, n=1, seed=3,
                                     poll_interval=0.01, return_image=True)
        self.assertIsNone(res["out"])
        self.assertEqual(res["pinned_pixels_preserved"], 0)
        got = np.asarray(res["image"])
        self.assertTrue((got[self.src_in_mask, :3] == DST_COLOR).all())
        # the generator was handed the (outline-stripped) master as its draft
        g = self.comfy.graphs()[0]
        self.assertTrue(any(n["class_type"] == "LoadImage" for n in g.values()))
        # T1-1 (BC): two passes by default, one upload each: pass 1 gets the master as its draft, pass 2 the
        # reduced pass-1 region to clean up on the sprite's grid
        self.assertEqual(len(self.comfy.graphs()), 2)
        self.assertEqual(len(self.comfy.uploads), 2)
        loads = [[n["inputs"]["image"] for n in gr.values() if n["class_type"] == "LoadImage"]
                 for gr in self.comfy.graphs()]
        self.assertEqual(loads, [["upload_0.png"], ["upload_1.png"]])

    def test_alpha_mask_and_errors(self) -> None:
        w, h = self.master.size
        amask = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        amask.paste((255, 0, 0, 255), (0, 0, w, 10))
        arr = inpaint.region_mask_array(amask)
        self.assertEqual(int(arr.sum()), w * 10)
        with self.assertRaises(ValueError):
            inpaint.inpaint_region(self.master, Image.new("L", (w, h), 0), "p", CRIMSON)
        with self.assertRaises(ValueError):
            inpaint.inpaint_region(self.master, Image.new("L", (4, 4), 255), "p", CRIMSON)
        with self.assertRaises(ValueError):
            inpaint.inpaint_region(self.master, self.mask, "p", CRIMSON, preset="style")
        self.assertEqual(self.comfy.prompts, {})

    def test_fully_pinned_mask_is_rejected_before_comfy(self) -> None:
        w, h = self.master.size
        mask = Image.new("L", (w, h), 0)
        mask.paste(255, (2, 2, 6, 6))
        pins = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        pins.paste((255, 255, 255, 255), (0, 0, 8, 8))  # covers the whole mask
        with self.assertRaisesRegex(ValueError, "every masked pixel is pinned"):
            inpaint.inpaint_region(self.master, mask, "p", CRIMSON, pin_mask=pins)
        self.assertEqual(self.comfy.prompts, {})


# ---------------------------------------------------------------------------
# generate_cast
# ---------------------------------------------------------------------------

def _manifest(**kw) -> dict:
    m = {
        "palette": "nes_crimson_hero",
        "preset": "kleinedit",
        "n": 1,
        "seed": 10,
        "members": [
            {"name": "hero", "archetype": "knight_right", "prompt": "crimson knight", "size": [32, 36]},
            {"name": "beast", "archetype": "quadruped_left", "prompt": "ember hound", "export": ["atlas"]},
            {"name": "blob", "archetype": "slime", "prompt": "crimson slime"},
        ],
    }
    m.update(kw)
    return m


class TestCastDryRun(_TmpCase):
    def test_dry_run_plans_without_comfy_or_files(self) -> None:
        with mock.patch.dict(os.environ, {"COMFY_URL": "http://127.0.0.1:9"}):
            res = inpaint.generate_cast(_manifest(), str(self.tmp / "cast"), dry_run=True)
        self.assertTrue(res["dry_run"])
        self.assertFalse((self.tmp / "cast").exists())
        self.assertEqual(res["anchor"], "hero")
        jobs = {j["name"]: j for j in res["jobs"]}
        self.assertEqual([j["name"] for j in res["jobs"]], ["hero", "beast", "blob"])
        self.assertIsNone(jobs["hero"]["ref"])
        self.assertEqual(jobs["beast"]["ref"], jobs["hero"]["out"])
        self.assertEqual(jobs["hero"]["rig"], "humanoid")
        self.assertEqual(jobs["hero"]["facing"], "right")
        self.assertEqual(jobs["beast"]["rig"], "quadruped")
        self.assertEqual(jobs["beast"]["export"], ["atlas"])
        # T2: a slime animates with the built-in blob rig (ARCHETYPE_INFO["slime"]["rig"]), so it is animated
        # and exported like the other members (it had no rig, so no frames, before round 2)
        self.assertEqual(jobs["blob"]["rig"], "blob")
        self.assertTrue(jobs["blob"]["animate"])
        self.assertEqual(jobs["blob"]["export"], jobs["hero"]["export"])
        self.assertEqual(jobs["hero"]["export"], ["atlas", "godot", "gif"])
        self.assertEqual([jobs[n]["seed"] for n in ("hero", "beast", "blob")], [10, 1010, 2010])
        # BC7: absent `outline_black` = gen's own policy (an outline only where the art has none, in its
        # darkest color), not a forced #000000 ring; `true` still asks for black
        self.assertIsNone(res["outline_black"])
        self.assertIs(inpaint.generate_cast(_manifest(outline_black=True), str(self.tmp / "cast"),
                                            dry_run=True)["outline_black"], True)
        json.dumps(res)

    def test_explicit_anchor_style_ref_and_toml(self) -> None:
        ref = self.tmp / "style.png"
        make_draft("knight_right", str(ref), palette_path=CRIMSON)
        man = _manifest()
        man["members"][2]["anchor"] = True
        res = inpaint.generate_cast(man, str(self.tmp / "c"), dry_run=True)
        self.assertEqual(res["anchor"], "blob")
        self.assertEqual(res["jobs"][0]["name"], "blob")
        self.assertTrue(all(j["ref"] == res["jobs"][0]["out"] for j in res["jobs"][1:]))
        res2 = inpaint.generate_cast(_manifest(), str(self.tmp / "c"), style_ref=str(ref), dry_run=True)
        self.assertTrue(all(j["ref"] == str(ref) for j in res2["jobs"]))
        toml = self.tmp / "cast.toml"
        toml.write_text(
            'palette = "nes_crimson_hero"\nstyle_ref = "style.png"\n\n'
            '[[members]]\nname = "hero"\narchetype = "knight_left"\nprompt = "knight"\n'
            '\n[[members]]\nname = "bat"\narchetype = "flyer"\nprompt = "bat"\nrig = "flyer"\n',
            encoding="utf-8",
        )
        res3 = inpaint.generate_cast(str(toml), str(self.tmp / "c"), dry_run=True)
        self.assertEqual(res3["style_ref"], str(ref))
        self.assertEqual([j["facing"] for j in res3["jobs"]], ["left", None])

    def test_manifest_validation(self) -> None:
        bad = [
            {"members": [{"name": "a", "archetype": "slime", "prompt": "x"}]},  # no palette
            _manifest(members=[]),
            _manifest(members=[{"name": "a b", "archetype": "slime", "prompt": "x"}]),
            _manifest(members=[{"name": "a", "archetype": "dragon", "prompt": "x"}]),
            _manifest(members=[{"name": "a", "archetype": "slime"}]),
            _manifest(members=[{"name": "a", "archetype": "slime", "prompt": "x", "rig": "octopus"}]),
            _manifest(members=[{"name": "a", "archetype": "slime", "prompt": "x", "colour": 1}]),
            _manifest(members=[{"name": "a", "archetype": "slime", "prompt": "x"},
                               {"name": "a", "archetype": "slime", "prompt": "y"}]),
            _manifest(members=[{"name": "a", "draft": "/nonexistent.png", "prompt": "x"}]),
            _manifest(preset="style"),
            _manifest(style_ref="/nonexistent.png"),
        ]
        for m in bad:
            with self.subTest(m=m), self.assertRaises((ValueError, FileNotFoundError)):
                inpaint.generate_cast(m, str(self.tmp / "c"), dry_run=True)


class TestCastLive(_ComfyCase):
    def _ref_nodes(self, graph: dict) -> list[str]:
        return [n["inputs"]["image"] for k, n in graph.items() if n["class_type"] == "LoadImage" and k != "img0"]

    def test_anchor_is_passed_as_ref_and_members_are_animated_exported(self) -> None:
        out = self.tmp / "cast"
        events: list[dict] = []
        # T1-2/T1-3: the gate now rejects flat shading (`value_structure`). The mock echoes the draft back as
        # the render, and a blockout on a 10-color palette has two values per hue, so the cast renders on the
        # 32-color gothic palette, where every echoed blockout is a clean render.
        res = inpaint.generate_cast(_manifest(palette="nes_master_gothic"), str(out), poll_interval=0.01,
                                    on_progress=events.append)
        self.assertFalse(res["dry_run"])
        self.assertTrue(res["pass"], res)
        self.assertTrue(Path(res["report"]).exists())
        members = {m["name"]: m for m in res["members"]}
        self.assertEqual(list(members), ["hero", "beast", "blob"])
        for m in members.values():
            self.assertTrue(Path(m["out"]).exists())
            self.assertTrue(Path(m["sheet"]).exists())

        graphs = self.comfy.graphs()
        # T1-1 (BC): two passes per draft-guided member; the style reference rides in pass 1, pass 2 cleans
        # the reduced sprite up on its own grid without one
        self.assertEqual(len(graphs), 2 * 3)
        pass1, pass2 = graphs[0::2], graphs[1::2]
        self.assertTrue(all(self._ref_nodes(g) == [] for g in pass2))
        self.assertEqual(self._ref_nodes(pass1[0]), [], "anchor renders without a style reference")
        hero_up = np.asarray(Image.open(members["hero"]["out"]).convert("RGBA"))
        for g in pass1[1:]:
            refs = self._ref_nodes(g)
            self.assertEqual(len(refs), 1, "every later member gets the anchor as --ref")
            ref_canvas = np.asarray(self.comfy.upload_image(refs[0]))
            # the uploaded reference is the anchor sprite, nearest-upscaled on a magenta canvas (T1-1: centered
            # inside an 8% key margin, `gen.draft_canvas`)
            k, side, ox, oy = gen.draft_canvas((hero_up.shape[1], hero_up.shape[0]), ref_canvas.shape[0])
            self.assertEqual(side, ref_canvas.shape[0])
            sample = ref_canvas[oy + k * 20 + k // 2, ox + k * 16 + k // 2]
            if hero_up[20, 16, 3] >= 128:
                self.assertEqual(tuple(sample), tuple(hero_up[20, 16, :3]))
            self.assertEqual(tuple(ref_canvas[0, 0]), KEY)

        hero = members["hero"]
        self.assertEqual(hero["animation"]["rig"], "humanoid")
        self.assertIn("walk_0", hero["animation"]["frames"])
        self.assertTrue(any(f.endswith(".tres") for f in hero["export"]["files"]))
        self.assertTrue(all(f.endswith((".png", ".json")) for f in members["beast"]["export"]["files"]))
        # T2: the slime animates with the built-in blob rig and is exported like the others
        self.assertEqual(members["blob"]["animation"]["rig"], "blob")
        self.assertIn("hop_0", members["blob"]["animation"]["frames"])
        self.assertTrue(any(f.endswith(".tres") for f in members["blob"]["export"]["files"]))

        cons = res["consistency"]
        self.assertTrue(cons["palette_locked"])
        self.assertEqual(cons["anchor"], "hero")
        self.assertEqual(cons["members"]["hero"]["jaccard_vs_anchor"], 1.0)
        self.assertTrue(0.0 <= cons["mean_jaccard_vs_anchor"] <= 1.0)
        self.assertGreater(len(cons["shared_colors"]), 0)
        self.assertEqual([e["name"] for e in events if e["event"] == "member_done"], ["hero", "beast", "blob"])

    def test_style_ref_goes_to_every_member(self) -> None:
        ref = self.tmp / "style.png"
        make_draft("humanoid_right", str(ref), palette_path=CRIMSON)
        man = _manifest(members=_manifest()["members"][:2])
        res = inpaint.generate_cast(man, str(self.tmp / "cast"), style_ref=str(ref), poll_interval=0.01)
        self.assertEqual(res["style_ref"], str(ref))
        graphs = self.comfy.graphs()
        self.assertEqual(len(graphs), 2 * 2)  # T1-1 (BC): two passes per member, the reference in pass 1
        self.assertTrue(all(self._ref_nodes(g) == [] for g in graphs[1::2]))
        style = np.asarray(Image.open(ref).convert("RGBA"))
        for g in graphs[0::2]:
            refs = self._ref_nodes(g)
            self.assertEqual(len(refs), 1)
            canvas = np.asarray(self.comfy.upload_image(refs[0]))
            # T1-1: the reference is centered inside an 8% key margin (`gen.draft_canvas`)
            k, side, ox, oy = gen.draft_canvas((style.shape[1], style.shape[0]), canvas.shape[0])
            self.assertEqual(side, canvas.shape[0])
            ys, xs = np.nonzero(style[..., 3] >= 128)
            y, x = int(ys[0]), int(xs[0])
            self.assertEqual(tuple(canvas[oy + y * k + k // 2, ox + x * k + k // 2]), tuple(style[y, x, :3]))
        self.assertTrue(all(m["ref"] == str(ref) for m in res["members"]))


if __name__ == "__main__":
    unittest.main()
