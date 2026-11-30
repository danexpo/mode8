"""Round-2 Studio server tests (T8): ST-11 export results / options / zip / open folder, ST-12 asset rename,
duplicate, delete + restore, canvas resize, frame add / duplicate / delete / move / duration / timing, ST-13
the gameplay-box editor API, ST-15 gen ``passes`` + ``advice`` (and the animate job's availability answer).

Offline: Starlette TestClient over a temp project (no ComfyUI; gen jobs use a stand-in ``generate_asset``).
Every mutation must be ONE journal entry that Undo reverts and Redo re-applies.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # shared Studio test harness
    from tests import test_studio as ts
except ImportError:  # pragma: no cover - run from inside tests/
    import test_studio as ts  # type: ignore[no-redef]

if ts.HAVE_STUDIO:
    from mode8.studio import app as studio_app
    from mode8.studio import assets_api
    from mode8.studio import jobs as jobs_mod

UNDO_KEYS = ("can_undo", "can_redo", "next_undo_op", "next_redo_op", "undo_deletes_asset", "next_undo_label",
             "next_redo_label", "undo_restores_asset")


def _tree(root: Path, name: str) -> dict[str, bytes]:
    d = root / "assets" / name
    if not d.is_dir():
        return {}
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()
            and p.name != "master.m8.json"}


def _sidecar(root: Path, name: str) -> dict:
    p = root / "assets" / name / "master.m8.json"
    if not p.is_file():
        return {}
    sc = json.loads(p.read_text())
    for k in ("sha256", "updated_at"):
        sc.pop(k, None)
    return sc


class _R2Case(ts._StudioCase):
    with_comfy = False

    def delete(self, path: str, body: dict | None = None):
        return self.client.request("DELETE", path, headers=H, json=body if body is not None else {})

    def ok(self, r, status: int = 200) -> dict:
        self.assertEqual(r.status_code, status, r.text[:800])
        return r.json()

    def err(self, r, status: int, etype: str | None = None) -> dict:
        self.assertEqual(r.status_code, status, r.text[:800])
        body = r.json()
        self.assertIs(body["ok"], False)
        if etype:
            self.assertEqual(body["error"]["type"], etype, body)
        return body["error"]

    def rigged(self, name: str = "hero") -> dict:
        self.create(name)
        self.ok(self.post(f"/api/assets/{name}/parts", {"mode": "default"}))
        return self.ok(self.post(f"/api/assets/{name}/rig", {}))

    def undo(self, name: str = "hero", **body) -> dict:
        return self.ok(self.post(f"/api/assets/{name}/undo", {"keep_asset": True, **body}))

    def redo(self, name: str = "hero") -> dict:
        return self.ok(self.post(f"/api/assets/{name}/redo", {}))

    def frames(self, name: str = "hero", **body) -> dict:
        return self.ok(self.post(f"/api/assets/{name}/frames", body))


H = ts.H


# ---------------------------------------------------------------------------
# ST-12: rename / duplicate / delete / restore
# ---------------------------------------------------------------------------

@unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra (starlette)")
class TestAssetOps(_R2Case):
    def test_rename_moves_everything_and_undo_renames_back(self) -> None:
        self.rigged()
        self.ok(self.put("/api/assets/hero/boxes", {"body": {"x": 1, "y": 1, "w": 4, "h": 4}}))
        before_files, before_sc = _tree(self.root, "hero"), _sidecar(self.root, "hero")
        out = self.ok(self.post("/api/assets/hero/rename", {"new_name": "knight"}))
        self.assertEqual((out["name"], out["renamed_from"]), ("knight", "hero"))
        self.assertEqual(out["next_undo_op"], "rename_asset")
        self.assertEqual(out["next_undo_label"], "Rename asset")
        self.assertEqual(out["undo_restores_asset"], "hero")
        self.assertFalse(out["undo_deletes_asset"])
        for k in UNDO_KEYS:
            self.assertIn(k, out)
        self.assertEqual(_tree(self.root, "knight"), before_files)
        sc = _sidecar(self.root, "knight")
        self.assertEqual(sc.pop("name"), "knight")
        before_sc.pop("name")
        self.assertEqual(sc, before_sc)
        self.assertFalse((self.root / "assets" / "hero").exists())  # empty folders pruned
        self.assertEqual([a["name"] for a in self.ok(self.get("/api/assets"))["assets"]], ["knight"])
        # one entry: undo on the new name renames back
        u = self.undo("knight")
        self.assertEqual(u["switch_to"], "hero")
        self.assertFalse(u["exists"])
        self.assertEqual(_tree(self.root, "hero"), before_files)
        self.assertFalse((self.root / "assets" / "knight").exists())
        self.assertEqual(self.ok(self.get("/api/assets/hero"))["name"], "hero")
        # the old history is intact again: hero's last step is the box edit
        self.assertEqual(self.ok(self.get("/api/assets/hero"))["next_undo_op"], "boxes_edit")
        r = self.redo("knight")
        self.assertEqual(r["switch_to"], "knight")
        self.assertTrue(r["exists"])
        self.assertEqual(_tree(self.root, "knight"), before_files)
        self.assertFalse((self.root / "assets" / "hero").exists())

    def test_rename_refusals(self) -> None:
        self.create("hero")
        self.create("other")
        self.err(self.post("/api/assets/hero/rename", {"new_name": "other"}), 409, "AssetExistsError")
        self.err(self.post("/api/assets/hero/rename", {"new_name": "Hero"}), 400, "InputError")
        self.err(self.post("/api/assets/hero/rename", {"new_name": "hero"}), 400, "InputError")
        self.err(self.post("/api/assets/hero/rename", {"new_name": "../x"}), 400, "InputError")
        self.err(self.post("/api/assets/nope/rename", {"new_name": "x"}), 404, "NotFoundError")
        self.err(self.post("/api/assets/hero/rename", {"new_name": "x", "zz": 1}), 400, "InputError")

    def test_undo_rename_refused_when_old_name_reused(self) -> None:
        self.create("hero")
        self.ok(self.post("/api/assets/hero/rename", {"new_name": "knight"}))
        self.create("hero", archetype=None)
        e = self.err(self.post("/api/assets/knight/undo", {"keep_asset": True}), 409, "AssetExistsError")
        self.assertEqual(e["asset"], "hero")
        self.assertTrue((self.root / "assets" / "knight" / "master.png").is_file())

    def test_duplicate_copies_and_undo_is_guarded_like_a_creation(self) -> None:
        self.rigged()
        src = _tree(self.root, "hero")
        out = self.ok(self.post("/api/assets/hero/duplicate", {}), 201)
        self.assertEqual((out["name"], out["duplicated_from"]), ("hero_copy", "hero"))
        self.assertTrue(out["undo_deletes_asset"])
        self.assertEqual(out["next_undo_label"], "Duplicate asset")
        self.assertEqual(_tree(self.root, "hero_copy"), src)
        self.assertEqual(_tree(self.root, "hero"), src)  # source untouched
        self.assertEqual(self.ok(self.post("/api/assets/hero/duplicate", {}), 201)["name"], "hero_copy2")
        self.assertEqual(self.ok(self.post("/api/assets/hero/duplicate", {"new_name": "twin"}), 201)["name"], "twin")
        e = self.err(self.post("/api/assets/twin/undo", {"keep_asset": True}), 400, "NothingToUndoError")
        self.assertTrue(e["guarded"])
        # an explicit undo (keep_asset false) removes the copy; redo brings it back
        u = self.ok(self.post("/api/assets/twin/undo", {"keep_asset": False}))
        self.assertFalse(u["exists"])
        self.assertFalse((self.root / "assets" / "twin").exists())
        self.assertTrue(self.redo("twin")["exists"])
        self.assertEqual(_tree(self.root, "twin"), src)
        self.err(self.post("/api/assets/hero/duplicate", {"new_name": "twin"}), 409, "AssetExistsError")

    def test_delete_restore_token_and_undo(self) -> None:
        self.rigged()
        files = _tree(self.root, "hero")
        sc = _sidecar(self.root, "hero")
        out = self.ok(self.delete("/api/assets/hero"))
        self.assertEqual(out["deleted"], "hero")
        self.assertEqual(out["next_undo_op"], "delete_asset")
        self.assertEqual(out["next_undo_label"], "Delete asset")
        self.assertFalse((self.root / "assets" / "hero").exists())
        self.err(self.get("/api/assets/hero"), 404, "NotFoundError")
        self.assertEqual(self.ok(self.get("/api/assets"))["assets"], [])
        restored = self.ok(self.post("/api/assets/restore", {"token": out["restore"]}))
        self.assertTrue(restored["restored"])
        self.assertEqual(_tree(self.root, "hero"), files)
        self.assertEqual(_sidecar(self.root, "hero"), sc)
        # the token is single-use: the delete is no longer the last step
        self.err(self.post("/api/assets/restore", {"token": out["restore"]}), 409, "ConflictError")
        self.err(self.post("/api/assets/restore", {"token": "hero:nope"}), 404, "NotFoundError")
        self.err(self.post("/api/assets/restore", {"token": 5}), 400, "InputError")
        # delete again, then a plain Undo (keep_asset guard does not apply) restores it too
        self.ok(self.delete("/api/assets/hero"))
        u = self.undo("hero")
        self.assertTrue(u["exists"])
        self.assertEqual(_tree(self.root, "hero"), files)
        self.err(self.delete("/api/assets/hero", {"expected_sha256": "0" * 64}), 409)
        self.err(self.delete("/api/assets/nope"), 404, "NotFoundError")

    def test_stale_token_after_name_reused(self) -> None:
        self.create("hero")
        tok = self.ok(self.delete("/api/assets/hero"))["restore"]
        self.create("hero", archetype=None)
        self.err(self.post("/api/assets/restore", {"token": tok}), 409, "ConflictError")


# ---------------------------------------------------------------------------
# ST-12: canvas resize
# ---------------------------------------------------------------------------

@unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra (starlette)")
class TestResize(_R2Case):
    def test_anchor_offsets(self) -> None:
        self.create("a", archetype=None, size=[10, 10])
        cases = {"nw": [0, 0], "c": [3, 2], "se": [7, 5], "n": [3, 0], "sw": [0, 5]}
        for anchor, off in cases.items():
            with self.subTest(anchor=anchor):
                out = self.ok(self.post("/api/assets/a/resize", {"width": 17, "height": 15, "anchor": anchor}))
                self.assertEqual(out["resize"]["offset"], off)
                self.assertEqual(out["size"], [17, 15])
                self.undo("a")
        out = self.ok(self.post("/api/assets/a/resize", {"width": 8, "height": 8, "offset": [-1, -2]}))
        self.assertEqual(out["resize"]["offset"], [-1, -2])
        self.err(self.post("/api/assets/a/resize", {"width": 8, "height": 8}), 400)  # already 8x8 at c
        self.err(self.post("/api/assets/a/resize", {"width": 0, "height": 8}), 400)
        self.err(self.post("/api/assets/a/resize", {"width": 9, "height": 8, "anchor": "x"}), 400)
        self.err(self.post("/api/assets/a/resize", {"width": 9, "height": 8, "anchor": "c", "offset": [0, 0]}), 400)
        self.err(self.post("/api/assets/a/resize", {"width": 9}), 400)

    def test_resize_moves_every_image_together_and_undoes_in_one_step(self) -> None:
        self.rigged()
        # an override, pins and a layer stack + edited boxes ride along
        frame = self.ok(self.get("/api/assets/hero/pixels/frame:walk_1"))
        arr = ts._decode_pixels(frame).copy()
        arr[0, 0] = (10, 200, 10, 255)
        self.ok(self.put("/api/assets/hero/pixels/frame:walk_1",
                         {"width": arr.shape[1], "height": arr.shape[0],
                          "rgba_b64": ts._rgba_b64(Image.fromarray(arr))}))
        m = self.master()
        w, h = m.shape[1], m.shape[0]
        pins = np.zeros((h, w, 4), np.uint8)
        pins[5, 5] = 255
        self.ok(self.put("/api/assets/hero/pixels/pins", {"width": w, "height": h,
                                                          "rgba_b64": ts._rgba_b64(Image.fromarray(pins))}))
        self.ok(self.put("/api/assets/hero/boxes", {"frames": {"attack": {"hitbox": {"x": 2, "y": 3, "w": 5, "h": 4}}}}))
        before = _tree(self.root, "hero")
        before_sc = _sidecar(self.root, "hero")
        out = self.ok(self.post("/api/assets/hero/resize", {"width": w + 6, "height": h + 4, "anchor": "s"}))
        dx, dy = out["resize"]["offset"]
        self.assertEqual((dx, dy), (3, 4))
        self.assertEqual(out["resize"]["cropped_pixels"], 0)
        self.assertFalse(out["stale"])  # frames moved with the master
        self.assertEqual(out["next_undo_label"], "Resize canvas")
        d = self.root / "assets" / "hero"
        for rel in ("master.png", "draft.png", "parts.png", "pins.png", "frames/walk_1.png", "overrides/walk_1.png"):
            with Image.open(d / rel) as im:
                self.assertEqual(im.size, (w + 6, h + 4), rel)
        new_m = self.master()
        np.testing.assert_array_equal(new_m[dy:dy + h, dx:dx + w], m)
        with Image.open(d / "pins.png") as im:
            self.assertEqual(np.asarray(im.convert("RGBA"))[5 + dy, 5 + dx, 3], 255)
        boxes = self.ok(self.get("/api/assets/hero/boxes"))
        self.assertEqual(boxes["frames"]["attack"]["hitbox"], {"x": 2 + dx, "y": 3 + dy, "w": 5, "h": 4})
        # a frame edit after the resize diffs against the resized base (no size mismatch)
        fr = ts._decode_pixels(self.ok(self.get("/api/assets/hero/pixels/frame:walk_1"))).copy()
        self.assertEqual(tuple(fr[dy, dx]), (10, 200, 10, 255))
        fr[1, 1] = (200, 10, 10, 255)
        self.ok(self.put("/api/assets/hero/pixels/frame:walk_1", {
            "width": fr.shape[1], "height": fr.shape[0], "rgba_b64": ts._rgba_b64(Image.fromarray(fr))}))
        self.undo()  # the frame edit
        u = self.undo()  # the resize, in one step
        self.assertEqual(u["op"], "resize_canvas")
        self.assertEqual(u["drift"], [])
        self.assertEqual(_tree(self.root, "hero"), before)
        self.assertEqual(_sidecar(self.root, "hero"), before_sc)

    def test_crop_counts_cut_pixels_and_clips_boxes(self) -> None:
        self.create("hero")
        m = self.master()
        h, w = m.shape[:2]
        self.ok(self.put("/api/assets/hero/boxes", {"body": {"x": 0, "y": 0, "w": w, "h": h}}))
        out = self.ok(self.post("/api/assets/hero/resize", {"width": w - 20, "height": h, "anchor": "w"}))
        self.assertGreater(out["resize"]["cropped_pixels"], 0)
        self.assertEqual(self.ok(self.get("/api/assets/hero/boxes"))["body"], {"x": 0, "y": 0, "w": w - 20, "h": h})

    def test_layered_asset_resizes_each_layer(self) -> None:
        self.create("hero")
        self.ok(self.post("/api/assets/hero/layers", {"name": "Top"}))
        layers = self.ok(self.get("/api/assets/hero/layers"))["layers"]
        self.assertEqual(len(layers), 2)
        m = self.master()
        out = self.ok(self.post("/api/assets/hero/resize", {"width": m.shape[1] + 2, "height": m.shape[0] + 2}))
        for layer in out["layers"]:
            with Image.open(self.root / "assets" / "hero" / "layers" / layer["file"]) as im:
                self.assertEqual(im.size, (m.shape[1] + 2, m.shape[0] + 2))
        np.testing.assert_array_equal(self.master()[1:-1, 1:-1], m)


# ---------------------------------------------------------------------------
# ST-12: frames
# ---------------------------------------------------------------------------

@unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra (starlette)")
class TestFrames(_R2Case):
    def test_detail_shapes(self) -> None:
        self.rigged()
        d = self.ok(self.get("/api/assets/hero"))
        walk = d["animations"]["walk"]
        self.assertEqual(len(walk["durations"]), len(walk["frames"]))
        self.assertTrue(all(isinstance(t, int) and t >= 1 for t in walk["durations"]))
        f = next(x for x in d["frames"] if x["name"] == "walk_0")
        self.assertEqual((f["ticks"], f["animations"], f["custom"]), (walk["durations"][0], ["walk"], False))
        self.assertEqual(f["duration_ms"], round(f["ticks"] * 1000 / walk["fps"]))
        self.assertEqual(d["frames_custom"], [])
        self.assertIsNone(d["boxes_sha256"])

    def test_each_op_is_one_undoable_entry(self) -> None:
        self.rigged()
        start = (_tree(self.root, "hero"), _sidecar(self.root, "hero"))
        steps = [
            ({"op": "add", "animation": "walk", "to": 1}, "Add frame"),
            ({"op": "add", "animation": "dance", "source": "master"}, "Add frame"),
            ({"op": "duplicate", "frame": "walk_2"}, "Duplicate frame"),
            ({"op": "move", "animation": "walk", "frame": "walk_0", "to": 3}, "Move frame"),
            ({"op": "duration", "animation": "walk", "frame": "walk_3", "ticks": 3}, "Frame duration"),
            ({"op": "timing", "animation": "walk", "fps": 12, "loop": False}, "Animation timing"),
            ({"op": "delete", "frame": "walk_1"}, "Delete frame"),
        ]
        states = [start]
        made = []
        for body, label in steps:
            with self.subTest(op=body["op"]):
                out = self.frames(**body)
                self.assertTrue(out["changed"])
                self.assertEqual(out["next_undo_label"], label)
                if body["op"] in ("add", "duplicate"):
                    made.append(out["frame"])
                states.append((_tree(self.root, "hero"), _sidecar(self.root, "hero")))
        d = self.ok(self.get("/api/assets/hero"))
        walk = d["animations"]["walk"]
        self.assertEqual(walk["fps"], 12)
        self.assertFalse(walk["loop"])
        self.assertNotIn("walk_1", walk["frames"])
        self.assertEqual(walk["durations"][walk["frames"].index("walk_3")], 3)
        self.assertEqual(d["animations"]["dance"]["frames"], ["dance_0"])
        self.assertEqual(sorted(d["frames_custom"]), sorted(made))
        self.assertEqual(len(set(made)), 3)
        # undo walks back through every state, redo forward again
        for i in range(len(steps), 0, -1):
            self.undo()
            self.assertEqual((_tree(self.root, "hero"), _sidecar(self.root, "hero")), states[i - 1], f"undo {i}")
        for i in range(1, len(steps) + 1):
            self.redo()
            self.assertEqual(_tree(self.root, "hero"), states[i][0], f"redo {i}")

    def test_add_duplicate_pixels_and_placement(self) -> None:
        rig = self.rigged()
        n_walk = len(rig["animations"]["walk"]["frames"])
        out = self.frames(op="add", animation="walk", to=0)
        self.assertEqual(out["frame"], f"walk_{n_walk}")
        self.assertEqual(out["animations"]["walk"]["frames"][0], out["frame"])
        blank = ts._decode_pixels(self.ok(self.get(f"/api/assets/hero/pixels/frame:{out['frame']}")))
        self.assertFalse(blank[..., 3].any())
        src = ts._decode_pixels(self.ok(self.get("/api/assets/hero/pixels/frame:walk_2")))
        out = self.frames(op="duplicate", frame="walk_2")
        walk = out["animations"]["walk"]["frames"]
        self.assertEqual(walk[walk.index("walk_2") + 1], out["frame"])
        dup = ts._decode_pixels(self.ok(self.get(f"/api/assets/hero/pixels/frame:{out['frame']}")))
        np.testing.assert_array_equal(dup, src)
        out = self.frames(op="add", animation="walk", source="master")
        np.testing.assert_array_equal(
            ts._decode_pixels(self.ok(self.get(f"/api/assets/hero/pixels/frame:{out['frame']}"))), self.master())

    def test_duration_and_index_addressing(self) -> None:
        rig = self.rigged()
        n = len(rig["animations"]["walk"]["frames"])
        self.frames(op="duplicate", frame="walk_0", animation="walk", to=n)  # walk_0 again at the end
        out = self.frames(op="duration", animation="walk", index=2, ticks=3)
        walk = out["animations"]["walk"]
        self.assertEqual(walk["durations"], [1, 1, 3] + [1] * (n - 2))
        f = next(x for x in out["frames"] if x["name"] == walk["frames"][2])
        self.assertEqual((f["ticks"], f["duration_ms"]), (3, round(3000 / walk["fps"])))
        out = self.frames(op="duration", animation="walk", index=2, ticks=None)
        self.assertEqual(out["animations"]["walk"]["durations"], [1] * (n + 1))
        sc = _sidecar(self.root, "hero")
        self.assertNotIn("durations", sc["frames"]["animations"]["walk"])  # stored only when one is not 1
        self.frames(op="duration", animation="walk", frame="walk_1", ticks=2)
        sc = _sidecar(self.root, "hero")
        self.assertEqual(sc["frames"]["animations"]["walk"]["durations"], [1, 2] + [1] * (n - 1))

    def test_refusals(self) -> None:
        self.rigged()
        bad = [
            ({"op": "fly"}, 400), ({"op": "add"}, 400), ({"op": "add", "animation": "bad name"}, 400),
            ({"op": "add", "animation": "walk", "frame": "x"}, 400),  # field the op does not take
            ({"op": "duplicate", "frame": "nope"}, 404), ({"op": "delete", "frame": "nope"}, 404),
            ({"op": "move", "animation": "walk", "frame": "walk_0", "to": 9}, 400),
            ({"op": "move", "animation": "nope", "frame": "walk_0", "to": 0}, 404),
            ({"op": "duration", "animation": "walk", "frame": "walk_0", "ticks": 0}, 400),
            ({"op": "duration", "animation": "walk", "frame": "walk_0", "ticks": 65}, 400),
            ({"op": "duration", "animation": "walk", "frame": "walk_0", "ticks": 1.5}, 400),
            ({"op": "duration", "animation": "walk", "frame": "walk_0", "duration_ms": 100}, 400),
            ({"op": "duration", "animation": "walk", "frame": "walk_0"}, 400),
            ({"op": "duration", "animation": "walk", "index": 1, "frame": "walk_0", "ticks": 2}, 400),
            ({"op": "timing", "animation": "walk"}, 400), ({"op": "timing", "animation": "walk", "fps": 0}, 400),
            ({"op": "timing", "animation": "walk", "loop": "yes"}, 400),
            ({"op": "delete", "frame": "walk_0", "index": 0}, 400),
        ]
        for body, status in bad:
            with self.subTest(body=body):
                self.err(self.post("/api/assets/hero/frames", body), status)

    def test_delete_keeps_a_frame_another_animation_uses(self) -> None:
        self.rigged()
        # an agent put walk_0 into a second animation (sidecar edit), then the user removes it from walk only
        scp = self.root / "assets" / "hero" / "master.m8.json"
        sc = json.loads(scp.read_text())
        sc["frames"]["animations"]["pose"] = {"frames": ["walk_0"], "fps": 4, "loop": False}
        scp.write_text(json.dumps(sc))
        fpath = self.root / "assets" / "hero" / "frames" / "walk_0.png"
        out = self.frames(op="delete", frame="walk_0", animation="walk")
        self.assertNotIn("walk_0", out["animations"]["walk"]["frames"])
        self.assertTrue(fpath.is_file())
        self.assertEqual(next(f for f in out["frames"] if f["name"] == "walk_0")["animations"], ["pose"])
        # removing its last use deletes the PNG, and the emptied animation goes with it
        out = self.frames(op="delete", frame="walk_0", animation="pose")
        self.assertFalse(fpath.is_file())
        self.assertNotIn("pose", out["animations"])
        self.undo()
        self.assertTrue(fpath.is_file())
        self.assertEqual(self.ok(self.get("/api/assets/hero"))["animations"]["pose"]["frames"], ["walk_0"])

    def test_rerig_keeps_custom_frames_and_their_animation(self) -> None:
        self.rigged()
        dup = self.frames(op="duplicate", frame="walk_1")["frame"]
        self.frames(op="move", animation="walk", frame=dup, to=0)
        self.frames(op="add", animation="taunt")
        before = (self.root / "assets" / "hero" / "frames" / f"{dup}.png").read_bytes()
        out = self.ok(self.post("/api/assets/hero/rig", {}))
        self.assertEqual(sorted(out["kept_custom_frames"]), sorted([dup, "taunt_0"]))
        self.assertEqual(sorted(out["kept_animations"]), ["taunt", "walk"])
        self.assertEqual(out["animations"]["walk"]["frames"][0], dup)
        self.assertEqual((self.root / "assets" / "hero" / "frames" / f"{dup}.png").read_bytes(), before)
        d = self.ok(self.get("/api/assets/hero"))
        self.assertEqual(sorted(d["frames_custom"]), sorted([dup, "taunt_0"]))
        self.assertIn("idle", d["animations"])  # the rig's other animations are its own

    def test_frames_on_an_asset_without_rig(self) -> None:
        self.create("hero", archetype=None, size=[16, 16])
        out = self.frames(op="add", animation="idle")
        self.assertEqual(out["frame"], "idle_0")
        self.assertFalse(out["stale"])
        self.frames(op="duplicate", frame="idle_0")
        r = self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas"]}))
        self.assertEqual(r["frame_count"], 2)
        self.assertEqual(r["animations"]["idle"]["frames"], ["idle_0", "idle_1"])


# ---------------------------------------------------------------------------
# ST-13: boxes
# ---------------------------------------------------------------------------

@unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra (starlette)")
class TestBoxes(_R2Case):
    def test_view_patch_auto_null_replace_and_undo(self) -> None:
        self.rigged()
        v = self.ok(self.get("/api/assets/hero/boxes"))
        for k in ("frame_size", "pivot", "frame_names", "body", "body_auto", "bounds", "hitbox_frames", "frames",
                  "computed", "overrides", "sha256", "export_applies", *UNDO_KEYS):
            self.assertIn(k, v)
        self.assertTrue(v["body_auto"])
        self.assertEqual(v["overrides"], {})
        self.assertIn("attack", v["hitbox_frames"])
        self.assertTrue(v["frames"]["attack"]["auto"]["hitbox"])
        hb = {"x": 3, "y": 4, "w": 6, "h": 5}
        out = self.ok(self.put("/api/assets/hero/boxes", {"frames": {"idle": {"hitbox": hb},
                                                                     "attack": {"hitbox": None}}}))
        self.assertTrue(out["changed"])
        self.assertEqual(out["next_undo_label"], "Edit boxes")
        self.assertEqual(out["frames"]["idle"]["hitbox"], hb)
        self.assertIsNone(out["frames"]["attack"]["hitbox"])
        self.assertIn("idle", out["hitbox_frames"])
        self.assertNotIn("attack", out["hitbox_frames"])
        doc = json.loads((self.root / "assets" / "hero" / "boxes.json").read_text())
        self.assertEqual(doc["schema"], "mode8.boxes/1")
        self.assertEqual(doc["frames"]["attack"], {"hitbox": None})
        # patch: unchanged keys stay; "auto" goes back to computed
        out = self.ok(self.put("/api/assets/hero/boxes", {"frames": {"attack": {"hitbox": "auto"}},
                                                          "body": {"x": 10, "y": 10, "w": 20, "h": 30}}))
        self.assertEqual(out["frames"]["idle"]["hitbox"], hb)
        self.assertEqual(out["frames"]["attack"]["hitbox"], v["frames"]["attack"]["hitbox"])
        self.assertFalse(out["body_auto"])
        same = self.ok(self.put("/api/assets/hero/boxes", {"frames": {"idle": {"hitbox": hb}}}))
        self.assertFalse(same["changed"])
        out = self.ok(self.put("/api/assets/hero/boxes", {"replace": True}))
        self.assertEqual(out["overrides"], {})
        self.assertFalse((self.root / "assets" / "hero" / "boxes.json").exists())
        self.undo()
        self.assertEqual(self.ok(self.get("/api/assets/hero/boxes"))["body"], {"x": 10, "y": 10, "w": 20, "h": 30})
        self.undo()
        self.undo()
        self.assertFalse((self.root / "assets" / "hero" / "boxes.json").exists())

    def test_validation(self) -> None:
        self.rigged()
        w, h = self.ok(self.get("/api/assets/hero/boxes"))["frame_size"]
        bad = [
            {"frames": {"idle": {"body": {"x": 0, "y": 0, "w": 1, "h": 1}}}},
            {"frames": {"nope": {"hitbox": None}}},
            {"frames": {"idle": {"hitbox": {"x": w - 2, "y": 0, "w": 3, "h": 1}}}},
            {"frames": {"idle": {"hitbox": {"x": 0, "y": 0, "w": 0, "h": 1}}}},
            {"frames": {"idle": {"hitbox": {"x": 0, "y": 0, "w": 1}}}},
            {"frames": {"idle": {"hitbox": {"x": True, "y": 0, "w": 1, "h": 1}}}},
            {"body": {"x": -1, "y": 0, "w": 1, "h": 1}},
            {"frames": []}, {"replace": "yes"},
        ]
        for body in bad:
            with self.subTest(body=body):
                self.err(self.put("/api/assets/hero/boxes", body), 400, "InputError")
        e = self.err(self.put("/api/assets/hero/boxes", {"frames": {"idle": {"body": None}}}), 400)
        self.assertIn("one shape for the whole sprite", e["msg"])
        self.err(self.put("/api/assets/hero/boxes", {"body": None, "expected_sha256": "0" * 64}), 409)

    def test_boxes_of_vanished_frames_are_kept_but_not_applied(self) -> None:
        self.rigged()
        bj = self.root / "assets" / "hero" / "boxes.json"
        bj.write_text(json.dumps({"schema": "mode8.boxes/1", "frames": {
            "breath": {"hitbox": None}, "idle": {"hitbox": {"x": 1, "y": 1, "w": 2, "h": 2}}}}))
        v = self.ok(self.get("/api/assets/hero/boxes"))
        self.assertEqual(v["orphaned"], ["breath"])
        self.assertEqual(v["frames"]["idle"]["hitbox"], {"x": 1, "y": 1, "w": 2, "h": 2})
        out = self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas", "godot_scene"]}))
        if assets_api.exporter_takes_box_overrides():
            self.assertTrue(out["boxes_applied"])
        self.assertTrue(any("breath" in w for w in out["warnings"]), out["warnings"])

    def test_frame_ops_carry_box_overrides(self) -> None:
        self.rigged()
        hb = {"x": 1, "y": 2, "w": 3, "h": 4}
        self.ok(self.put("/api/assets/hero/boxes", {"frames": {"walk_1": {"hurtbox": hb}}}))
        dup = self.frames(op="duplicate", frame="walk_1")["frame"]
        self.assertEqual(self.ok(self.get("/api/assets/hero/boxes"))["frames"][dup]["hurtbox"], hb)
        self.frames(op="delete", frame="walk_1")
        doc = json.loads((self.root / "assets" / "hero" / "boxes.json").read_text())
        self.assertNotIn("walk_1", doc["frames"])

    def test_export_uses_box_overrides_when_the_exporter_takes_them(self) -> None:
        self.rigged()
        self.ok(self.put("/api/assets/hero/boxes", {"frames": {"idle": {"hitbox": {"x": 3, "y": 4, "w": 6, "h": 5}}}}))
        seen = {}
        real = studio_app.export_sprites

        def fake(*args, box_overrides=None, **kw):
            seen["box_overrides"] = box_overrides
            return real(*args, **kw)

        with mock.patch.object(studio_app, "export_sprites", fake), \
                mock.patch("mode8.export.export_sprites", fake):
            out = self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas", "godot_scene"]}))
        self.assertTrue(out["boxes_applied"])
        self.assertEqual(out["warnings"], [])
        self.assertEqual(seen["box_overrides"]["frames"]["idle"]["hitbox"], {"x": 3, "y": 4, "w": 6, "h": 5})
        if not assets_api.exporter_takes_box_overrides():
            out = self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas", "godot_scene"]}))
            self.assertFalse(out["boxes_applied"])
            self.assertEqual(len(out["warnings"]), 1)
            self.assertNotIn("--", out["warnings"][0])

    @unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra")
    def test_boxes_round_trip_into_the_godot_scene(self) -> None:
        if not assets_api.exporter_takes_box_overrides():
            self.skipTest("export_sprites has no box_overrides yet (T5, round 2)")
        self.rigged()
        hb = {"x": 3, "y": 4, "w": 6, "h": 5}
        self.ok(self.put("/api/assets/hero/boxes", {"frames": {"attack": {"hitbox": hb}}}))
        out = self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas", "godot_scene"]}))
        self.assertTrue(out["boxes_applied"])
        scene = out.get("godot_scene") or {}
        self.assertEqual(scene["boxes"]["frames"]["attack"]["hitbox"], hb)


# ---------------------------------------------------------------------------
# ST-11: export
# ---------------------------------------------------------------------------

@unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra (starlette)")
class TestExport(_R2Case):
    def test_new_options_reach_export_sprites(self) -> None:
        self.rigged()
        seen = {}
        real = studio_app.export_sprites

        def spy(*args, **kw):
            seen.update(kw)
            return real(*args, **kw)

        with mock.patch.object(studio_app, "export_sprites", spy):
            self.ok(self.post("/api/assets/hero/export", {
                "formats": ["atlas", "gif", "godot_scene", "normal"], "bevel": "auto", "relief": 3,
                "scene_kind": "static", "gif_transparent": True}))
        self.assertEqual((seen["bevel"], seen["relief"], seen["scene_kind"], seen["gif_transparent"]),
                         ("auto", 3.0, "static", True))
        with mock.patch.object(studio_app, "export_sprites", spy):
            self.ok(self.post("/api/assets/hero/export", {"formats": ["normal"], "bevel": 1.5}))
        self.assertEqual(seen["bevel"], 1.5)
        for body in ({"scene_kind": "tree"}, {"gif_transparent": "yes"}, {"bevel": "flat"}, {"relief": 99},
                     {"relief": "x"}):
            with self.subTest(body=body):
                self.err(self.post("/api/assets/hero/export", {"formats": ["atlas", "normal"], **body}), 400)

    def test_result_card_listing_zip(self) -> None:
        self.rigged()
        out = self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas", "godot", "gif", "godot_scene"]}))
        names = {f["name"]: f for f in out["file_list"]}
        for expect, kind in (("hero_atlas.png", "image"), ("hero_atlas.json", "data"), ("hero.tres", "godot"),
                             ("hero.gif", "animation"), ("hero.tscn", "godot"), ("mode8_actor.gd", "godot")):
            self.assertIn(expect, names)
            self.assertEqual(names[expect]["kind"], kind)
            self.assertEqual(names[expect]["bytes"],
                             (self.root / "exports" / "hero" / expect).stat().st_size)
            self.assertEqual(names[expect]["path"], f"exports/hero/{expect}")
            r = self.get(names[expect]["url"])
            self.assertEqual(r.status_code, 200, expect)
        self.assertEqual(out["total_bytes"], sum(f["bytes"] for f in out["file_list"]))
        self.assertEqual((out["zip_url"], out["open_url"]), ("/api/exports/hero.zip", "/api/exports/hero/open"))
        listing = self.ok(self.get("/api/exports/hero"))
        self.assertTrue(listing["exists"])
        self.assertEqual({f["name"] for f in listing["file_list"]}, set(names))
        self.assertTrue(listing["updated_at"].endswith("Z"))
        r = self.get("/api/exports/hero.zip")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "application/zip")
        self.assertIn('filename="hero_export.zip"', r.headers["content-disposition"])
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            self.assertEqual(set(zf.namelist()), {f"hero/{n}" for n in names})
            self.assertEqual(zf.read("hero/hero_atlas.png"),
                             (self.root / "exports" / "hero" / "hero_atlas.png").read_bytes())
        self.assertEqual(self.get("/api/exports/hero.zip").content, r.content)  # byte-stable
        self.assertFalse(self.ok(self.get("/api/exports/nobody"))["exists"])
        self.err(self.get("/api/exports/nobody.zip"), 404, "NotFoundError")

    def test_info_lists_the_round2_features(self) -> None:
        routes = self.ok(self.get("/api/info"))["routes"]
        for k in ("asset_rename", "asset_duplicate", "asset_delete", "asset_restore", "resize", "frames", "boxes",
                  "export_list", "export_zip"):
            self.assertIs(routes[k], True, k)
        self.assertIs(routes["export_open"], False)  # the TestClient is not on this machine
        self.assertIs(routes["boxes_export"], assets_api.exporter_takes_box_overrides())
        self.assertIsInstance(routes["jobs_animate"], bool)
        self.assertIsInstance(routes["gen_passes"], bool)
        with mock.patch.object(studio_app, "_is_local_client", lambda host: True), \
                mock.patch.object(studio_app, "folder_opener", lambda: (["xdg-open"], None)):
            self.assertIs(self.ok(self.get("/api/info"))["routes"]["export_open"], True)

    def test_open_folder(self) -> None:
        self.create("hero")
        self.err(self.post("/api/exports/hero/open", {}), 404)
        self.ok(self.post("/api/assets/hero/export", {"formats": ["atlas"]}))
        out = self.ok(self.post("/api/exports/hero/open", {}))  # TestClient is not a loopback peer
        self.assertFalse(out["opened"])
        self.assertTrue(out["reason"])
        self.assertEqual(out["path"], str((self.root / "exports" / "hero").resolve()))
        calls = []
        with mock.patch.object(studio_app, "_is_local_client", lambda host: True), \
                mock.patch.object(studio_app, "open_folder", lambda path: (calls.append(path) or (True, None))):
            out = self.ok(self.post("/api/exports/hero/open", {}))
        self.assertEqual((out["opened"], calls), (True, [out["path"]]))
        with mock.patch.dict(os.environ, {"MODE8_NO_OPEN": "1"}):
            self.assertEqual(studio_app.open_folder("/tmp")[0], False)
        self.assertTrue(studio_app._is_local_client("127.0.0.1"))
        self.assertTrue(studio_app._is_local_client("::1"))
        self.assertFalse(studio_app._is_local_client("192.168.1.5"))
        self.assertFalse(studio_app._is_local_client(None))


# ---------------------------------------------------------------------------
# ST-15: gen passes + advice, animate availability
# ---------------------------------------------------------------------------

def _fake_gen(failed: list[str], with_passes: bool = True, seen: dict | None = None):
    def run(prompt, out_path, palette_path=None, **kw):
        if seen is not None:
            seen.update(kw)
        cdir = Path(kw["keep_candidates"])
        size = kw.get("size") or (16, 16)
        cands = []
        for i in range(1, int(kw.get("n") or 1) + 1):
            Image.new("RGBA", size, (200, 40, 40, 255)).save(cdir / f"cand_{i}.png")
            cands.append({"index": i, "seed": i, "score": 0.5, "pass": not failed, "failed_rules": list(failed),
                          "file": str(cdir / f"cand_{i}.png")})
        used = kw.get("passes") or 1
        if kw.get("draft_path"):  # animate: the frame is the pose draft tinted, so frames differ
            with Image.open(kw["draft_path"]) as im:
                best = im.convert("RGBA")
        else:
            best = Image.new("RGBA", size, (200, 40, 40, 255))
        best.save(out_path)
        if kw.get("on_progress"):
            kw["on_progress"]({"event": "submitted", "index": 1, "prompt_id": "p1"})
            kw["on_progress"]({"event": "progress", "index": 1, "step": 2, "steps": 4, "stage": "sampling"})
            kw["on_progress"]({"event": "rendered", "index": 1, "prompt_id": "p1"})
        return {"candidates": cands, "chosen_index": 1, "pass": not failed, "passes": used,
                "lint_errors": [{"rule": r} for r in failed], "warnings": [], "out": out_path}

    if with_passes:
        def wrapped(prompt, out_path, palette_path=None, *, passes=None, **kw):
            return run(prompt, out_path, palette_path, passes=passes, **kw)
        return wrapped
    return run


@unittest.skipUnless(ts.HAVE_STUDIO, "needs the studio extra (starlette)")
class TestJobsR2(_R2Case):
    def wait_job(self, job_id: str, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            job = self.ok(self.get(f"/api/jobs/{job_id}"))
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            if time.monotonic() > deadline:
                self.fail(f"job {job_id} still {job['status']}")
            time.sleep(0.02)

    def test_passes_reach_generate_asset_and_soft_advice(self) -> None:
        self.create("hero")
        seen: dict = {}
        with mock.patch.object(jobs_mod.gen, "generate_asset", _fake_gen(["sharpness"], seen=seen)):
            job = self.ok(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "knight", "n": 2}), 202)
            job = self.wait_job(job["job_id"])
            self.assertEqual(job["status"], "completed", job)
            self.assertIsNone(seen["passes"])  # T1-1's automatic default
            self.assertEqual([a["code"] for a in job["advice"]], ["soft"])
            self.assertEqual(job["advice"][0]["params"], {"passes": 2})
            self.assertNotIn("--", job["advice"][0]["text"])
            self.assertEqual(job["candidates"][0]["advice"][0]["code"], "soft")
            # acting on the advice: retry with the second pass
            retry = self.ok(self.post(f"/api/jobs/{job['job_id']}/retry", job["advice"][0]["params"]), 202)
            self.assertEqual(retry["params"]["passes"], 2)
            retry = self.wait_job(retry["job_id"])
            self.assertEqual(seen["passes"], 2)
            self.assertEqual(retry["advice"][0]["params"], {"seed": None})  # already sharp-pass: try a new seed
        self.err(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "passes": 3}), 400)
        self.err(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "passes": True}), 400)

    def test_advice_codes(self) -> None:
        adv = jobs_mod.candidate_advice(["value_structure", "key_residue", "bg_shape", "detail_loss", "colors"], 1)
        self.assertEqual([a["code"] for a in adv], ["soft", "values", "key_residue", "background"])
        self.assertEqual(jobs_mod.candidate_advice([], 1), [])
        self.assertEqual(jobs_mod.candidate_advice(None, 1), [])

    def test_passes_without_support_runs_one_pass_with_a_warning(self) -> None:
        self.create("hero")
        with mock.patch.object(jobs_mod.gen, "generate_asset", _fake_gen([], with_passes=False)):
            job = self.ok(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "k", "n": 1, "passes": 2}), 202)
            job = self.wait_job(job["job_id"])
        self.assertEqual(job["status"], "completed", job)
        self.assertTrue(any("second pass" in w for w in job["warnings"]))
        self.assertEqual(job["advice"], [])

    def test_animate_job_streams_frames_and_accepts_in_one_step(self) -> None:
        self.rigged()
        labels: list[str] = []
        mgr = self.app.state.studio.jobs
        real_label = mgr._label

        def spy(job, priv):
            out = real_label(job, priv)
            labels.append(out)
            return out

        self.err(self.post("/api/jobs/animate", {"asset": "hero", "animation": "walk"}), 400)  # no prompt to reuse
        self.err(self.post("/api/jobs/animate", {"asset": "hero", "animation": "moonwalk", "prompt": "k"}), 400)
        with mock.patch.object(jobs_mod.gen, "generate_asset", _fake_gen([])), \
                mock.patch.object(type(mgr), "_label", staticmethod(spy)):
            job = self.ok(self.post("/api/jobs/animate", {"asset": "hero", "animation": "walk", "prompt": "knight",
                                                          "seed": 7}), 202)
            self.assertEqual(job["kind"], "animate")
            n = job["frames_total"]
            self.assertGreaterEqual(n, 4)
            self.assertEqual([f["status"] for f in job["frames"]], ["pending"] * n)
            self.assertEqual(job["animation"], "walk")
            job = self.wait_job(job["job_id"])
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(job["frames_done"], n)
        self.assertEqual([f["status"] for f in job["frames"]], ["done"] * n)
        self.assertTrue(any(l.startswith("Posing frame 1 of") for l in labels), labels)
        self.assertTrue(any(l.startswith("Repainting frame") and "step 2 of 4" in l for l in labels), labels)
        self.assertTrue(any(l.startswith("Cleaning up frame") for l in labels), labels)
        self.assertEqual(job["stage_label"], f"Done: {n} frames")
        for f in job["frames"]:
            r = self.get(f["url"])
            self.assertEqual(r.status_code, 200)
        names = [f["name"] for f in job["frames"]]
        before = (_tree(self.root, "hero"), _sidecar(self.root, "hero"))
        self.err(self.post(f"/api/jobs/{job['job_id']}/accept", {"index": 1}), 400)
        out = self.ok(self.post(f"/api/jobs/{job['job_id']}/accept", {}))
        self.assertEqual(out["frames_written"], names)
        self.assertEqual(out["next_undo_label"], "Accept AI animation")
        self.assertEqual(out["animations"]["walk"]["frames"], names)
        self.assertEqual(sorted(set(out["frames_custom"]) & set(names)), sorted(names))
        frame0 = ts._decode_pixels(self.ok(self.get(f"/api/assets/hero/pixels/frame:{names[0]}")))
        cand0 = np.asarray(Image.open(io.BytesIO(self.get(job["frames"][0]["url"]).content)).convert("RGBA"))
        np.testing.assert_array_equal(frame0, cand0)
        # a re-rig keeps the accepted animation
        rig = self.ok(self.post("/api/assets/hero/rig", {}))
        self.assertIn("walk", rig["kept_animations"])
        u = self.undo()  # a re-rig is not journaled: this undoes the accept, frames and timing at once
        self.assertEqual(u["op"], "accept_animate")
        after = _tree(self.root, "hero")
        for name in names:
            self.assertEqual(after.get(f"frames/{name}.png"), before[0].get(f"frames/{name}.png"), name)
        sc = _sidecar(self.root, "hero")
        self.assertIsNone(sc["frames"].get("custom"))
        self.assertEqual(sc["frames"]["animations"]["walk"], before[1]["frames"]["animations"]["walk"])

    def test_animate_needs_an_archetype_and_the_keyframe_api(self) -> None:
        self.create("blank", archetype=None)
        e = self.err(self.post("/api/jobs/animate", {"asset": "blank", "animation": "walk", "prompt": "x"}), 400)
        self.assertIn("archetype", e["msg"])
        self.create("hero")
        import mode8.keyframes as kf

        with mock.patch.object(kf, "keyframe_drafts", None):
            e = self.err(self.post("/api/jobs/animate", {"asset": "hero", "animation": "walk", "prompt": "x"}), 400)
        self.assertIs(e["unavailable"], True)
        self.err(self.post("/api/jobs/animate", {"asset": "hero", "prompt": "x"}), 400)
        self.err(self.post("/api/jobs/animate", {"asset": "hero", "animation": "walk", "prompt": "x", "zz": 1}), 400)

    def test_pass_label(self) -> None:
        mgr = self.app.state.studio.jobs
        job = {"stage": "rendering", "candidates_total": 2, "candidate": 1, "step": 3, "steps": 8, "kind": "gen"}
        self.assertEqual(mgr._label(job, {"pass": (2, 2)}), "Rendering candidate 1 of 2 (pass 2 of 2, step 3 of 8)")
        self.assertEqual(mgr._label(job, {}), "Rendering candidate 1 of 2 (step 3 of 8)")


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# GUI: each ST-12 action through the real page (headless Chromium), and its Undo
# ---------------------------------------------------------------------------

try:
    from tests import test_studio_gui_v11 as gui
except ImportError:  # pragma: no cover - run from inside tests/
    import test_studio_gui_v11 as gui  # type: ignore[no-redef]
from browser_harness import CTRL, BrowserSession, find_browser, skip_without_browser  # noqa: E402

M = "window.__mode8"


@unittest.skipUnless(ts.HAVE_STUDIO and gui.HAVE_UVICORN, "the studio extra (starlette, uvicorn) is not installed")
@unittest.skipUnless(find_browser(), "no Chromium/Chrome binary found (set CHROMIUM_BIN)")
@skip_without_browser
class StudioR2GuiTest(unittest.TestCase):
    """Rename, duplicate, delete + restore, canvas size and frame management, driven through the page."""

    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "disabled:"}):
            cls.b = BrowserSession(viewport=(1280, 800))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.b.close()

    def setUp(self) -> None:
        import tempfile

        from mode8.project import init_project

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="gui-r2")
        self.live = gui._Live(self.root)
        self.addCleanup(self.live.close)
        self.b.set_viewport(1280, 800)
        self.b.exceptions.clear()

    def make(self, name: str = "hero", rig: bool = False) -> None:
        self.live.request("POST", "/api/assets", {"name": name, "archetype": "knight_right"})
        if rig:
            self.live.request("POST", f"/api/assets/{name}/parts", {"mode": "default"})
            self.live.request("POST", f"/api/assets/{name}/rig", {})

    def open(self, asset: str) -> None:
        self.b.goto(self.live.url(asset))
        self.b.wait_for(f"!!{M}", timeout=15)
        self.b.evaluate(f"{M}.ready", timeout=30)
        self.assertEqual(self.b.evaluate(f"{M}.S.name"), asset)
        self.settle()

    def settle(self) -> None:
        self.b.evaluate(f"{M}.settle ? {M}.settle() : null", timeout=30)

    def ctrl_z(self, shift: bool = False) -> None:
        # focus the page without clicking the canvas (a click would paint with the current tool)
        self.b.evaluate("(() => { if (document.activeElement) document.activeElement.blur(); return true; })()")
        self.b.key("z", modifiers=CTRL | (8 if shift else 0))
        self.settle()

    def prompt(self, value: str | None = None) -> None:
        self.b.wait_for("document.getElementById('dlg-prompt').open", timeout=10)
        if value is not None:
            self.b.evaluate(f"(() => {{ const i = document.getElementById('prompt-input'); i.value = {json.dumps(value)};"
                            " return true; })()")
        self.b.click_element("#prompt-ok")

    def assets(self) -> list[str]:
        return sorted(p.name for p in (self.root / "assets").iterdir() if (p / "master.png").is_file())

    def test_rename_then_ctrl_z_renames_back(self) -> None:
        self.make()
        self.open("hero")
        self.b.evaluate(f"{M}.renameAsset('hero')", await_promise=False)
        self.prompt("knight")
        self.b.wait_for(f"{M}.S.name === 'knight'", timeout=15)
        self.b.wait_for("[...document.querySelectorAll('#toasts > *')].some((t) => /Renamed to knight/.test("
                        "t.textContent))", timeout=15)  # the page has opened the renamed asset
        self.settle()
        self.assertEqual(self.assets(), ["knight"])
        self.ctrl_z()
        self.b.wait_for(f"{M}.S.name === 'hero'", timeout=15)
        self.assertEqual(self.assets(), ["hero"])
        self.assertEqual(list(self.b.exceptions), [])

    def test_duplicate_then_delete_and_undo_from_the_notice(self) -> None:
        self.make()
        self.open("hero")
        self.b.evaluate(f"{M}.duplicateAsset('hero')", await_promise=False)
        self.prompt()  # the suggested name
        self.b.wait_for(f"{M}.S.name === 'hero_copy'", timeout=15)
        self.assertEqual(self.assets(), ["hero", "hero_copy"])
        self.b.evaluate(f"{M}.deleteAsset('hero_copy')", await_promise=False)
        self.b.wait_for("document.getElementById('dlg-confirm').open", timeout=10)
        self.b.click_element("#confirm-ok")
        self.b.wait_for(f"{M}.S.name === 'hero'", timeout=15)
        self.assertEqual(self.assets(), ["hero"])
        undo_btn = ("[...document.querySelectorAll('#toasts button')].find((b) => /undo/i.test(b.textContent))")
        self.b.wait_for(f"!!{undo_btn}", timeout=10)
        self.b.evaluate(f"{undo_btn}.click()")
        self.b.wait_for(f"{M}.S.name === 'hero_copy'", timeout=15)
        self.assertEqual(self.assets(), ["hero", "hero_copy"])
        self.assertEqual(list(self.b.exceptions), [])

    def test_canvas_size_dialog_and_undo(self) -> None:
        self.make()
        self.open("hero")
        with Image.open(self.root / "assets" / "hero" / "master.png") as im:
            w, h = im.size
        self.b.evaluate(f"{M}.openResizeDialog()", await_promise=False)
        self.b.wait_for("document.getElementById('dlg-resize').open", timeout=10)
        self.b.evaluate(f"(() => {{ document.getElementById('resize-w').value = '{w + 8}';"
                        f" document.getElementById('resize-h').value = '{h + 4}'; return true; }})()")
        self.b.click_element("#resize-anchor [data-anchor='s']")
        self.b.click_element("#resize-ok")
        self.b.wait_for(f"!document.getElementById('dlg-resize').open", timeout=15)
        self.settle()
        with Image.open(self.root / "assets" / "hero" / "master.png") as im:
            self.assertEqual(im.size, (w + 8, h + 4))
        self.ctrl_z()
        with Image.open(self.root / "assets" / "hero" / "master.png") as im:
            self.assertEqual(im.size, (w, h))
        self.assertEqual(list(self.b.exceptions), [])

    def test_frame_duplicate_and_delete_from_the_filmstrip(self) -> None:
        self.make(rig=True)
        self.open("hero")
        self.b.evaluate(f"(() => {{ {M}.S.anim = 'walk'; {M}.timeline.render(); return true; }})()")
        sc = lambda: json.loads((self.root / "assets" / "hero" / "master.m8.json").read_text())  # noqa: E731
        walk0 = list(sc()["frames"]["animations"]["walk"]["frames"])
        cards = "[...document.querySelectorAll('#filmstrip .frame')]"
        self.b.wait_for(f"{cards}.length === {len(walk0)}", timeout=10)
        self.b.evaluate(f"{cards}[1].querySelector('.frame-more').click()")
        item = ("[...document.querySelectorAll('#ctx-menu .menu-item')]"
                ".find((b) => b.textContent.trim() === 'Duplicate')")
        self.b.wait_for(f"!!{item}", timeout=10)
        self.b.evaluate(f"{item}.click()")
        self.b.wait_for(f"{cards}.length === {len(walk0) + 1}", timeout=15)
        walk1 = sc()["frames"]["animations"]["walk"]["frames"]
        self.assertEqual(len(walk1), len(walk0) + 1)
        self.assertEqual(walk1[:2], walk0[:2])
        new = walk1[2]
        self.assertTrue((self.root / "assets" / "hero" / "frames" / f"{new}.png").is_file())
        # the card's menu deletes it again
        self.b.evaluate(f"{cards}[2].querySelector('.frame-more').click()")
        item = ("[...document.querySelectorAll('#ctx-menu .menu-item')]"
                ".find((b) => b.textContent.trim() === 'Delete from walk')")
        self.b.wait_for(f"!!{item}", timeout=10)
        self.b.evaluate(f"{item}.click()")
        self.b.wait_for(f"{cards}.length === {len(walk0)}", timeout=15)
        self.assertEqual(sc()["frames"]["animations"]["walk"]["frames"], walk0)
        self.ctrl_z()  # brings the deleted frame back
        self.b.wait_for(f"{cards}.length === {len(walk0) + 1}", timeout=15)
        self.assertEqual(sc()["frames"]["animations"]["walk"]["frames"], walk1)
        self.assertEqual(list(self.b.exceptions), [])
