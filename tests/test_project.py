"""Tests for the file-backed project format (mode8.project)."""
from __future__ import annotations

import json
import os
import tempfile
import tomllib
import unittest

from mode8.errors import NothingToRedoError, NothingToUndoError
from pathlib import Path

import numpy as np
from PIL import Image

from mode8.project import (
    ERASE_PIXEL,
    ConflictError,
    Mode8Project,
    atomic_write_bytes,
    atomic_write_image,
    atomic_write_json,
    compose_frame_with_override,
    compute_override_diff,
    dumps_toml,
    init_project,
    sha256_bytes,
    sha256_file,
)


def solid(size=(8, 8), color=(200, 30, 30, 255)) -> Image.Image:
    return Image.new("RGBA", size, color)


def px(im: Image.Image, xy):
    return im.convert("RGBA").getpixel(xy)


def canon(im: Image.Image) -> np.ndarray:
    a = np.array(im.convert("RGBA"))
    a[a[..., 3] <= 1] = 0
    return a


class ProjectTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "proj"
        init_project(self.root, name="demo", default_size=(8, 8))
        self.proj = Mode8Project(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def master(self, name="hero") -> Image.Image:
        with Image.open(self.root / "assets" / name / "master.png") as im:
            return im.convert("RGBA").copy()


class TestInitAndConfig(ProjectTestBase):
    def test_layout_and_toml_round_trip(self):
        for sub in ("palettes", "assets", ".mode8/snapshots", ".mode8/candidates"):
            self.assertTrue((self.root / sub).is_dir(), sub)
        with open(self.root / "mode8.toml", "rb") as fh:
            raw = tomllib.load(fh)
        self.assertEqual(raw["name"], "demo")
        self.assertEqual(raw["default_size"], [8, 8])
        self.assertEqual(raw["default_palette"], "nes_crimson_hero")
        self.assertEqual(raw["comfy_url"], "http://127.0.0.1:8188")
        self.assertNotIn("export", raw)  # the dead [export] table is no longer written

        cfg = self.proj.load_config()
        self.assertNotIn("export", cfg)
        cfg["name"] = 'Quote "test" \\ path'
        cfg["export"] = {"out_dir": "export", "engine": {"kind": "generic", "scale": 2, "trim": True}}
        self.proj.save_config(cfg)
        self.assertEqual(self.proj.load_config(), cfg)

    def test_init_is_idempotent(self):
        cfg = self.proj.load_config()
        cfg["comfy_url"] = "http://localhost:9999"
        self.proj.save_config(cfg)
        again = init_project(self.root, name="other")
        self.assertEqual(again["comfy_url"], "http://localhost:9999")
        self.assertEqual(again["name"], "demo")

    def test_dumps_toml_parses(self):
        data = {"a": 1, "b": 2.5, "c": "x\ny", "d": [1, 2], "e": False, "t": {"u": {"v": "w"}}}
        self.assertEqual(tomllib.loads(dumps_toml(data)), data)


class TestPathsAndAtomic(ProjectTestBase):
    def test_path_confinement(self):
        self.assertEqual(self.proj.resolve_path("assets/x.png"), self.root.resolve() / "assets" / "x.png")
        for bad in ("../escape", "assets/../../escape", "/etc/passwd", "", "a\\..\\..\\b"):
            with self.assertRaises(ValueError, msg=bad):
                self.proj.resolve_path(bad)

    def test_symlink_escape_rejected(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        os.symlink(outside, self.root / "assets" / "link")
        with self.assertRaises(ValueError):
            self.proj.resolve_path("assets/link/file.png")
        with self.assertRaises(ValueError):
            self.proj.create_asset("../evil")

    def test_atomic_writes_and_hashes(self):
        p = self.tmp / "sub" / "f.bin"
        sha = atomic_write_bytes(p, b"hello")
        self.assertEqual(sha, sha256_bytes(b"hello"))
        self.assertEqual(sha256_file(p), sha)
        self.assertIsNone(sha256_file(self.tmp / "missing"))
        jsha = atomic_write_json(self.tmp / "a.json", {"b": 1, "a": 2})
        self.assertEqual(sha256_file(self.tmp / "a.json"), jsha)
        self.assertEqual(json.loads((self.tmp / "a.json").read_text()), {"a": 2, "b": 1})
        isha = atomic_write_image(self.tmp / "i.png", solid())
        self.assertEqual(sha256_file(self.tmp / "i.png"), isha)
        leftovers = [x for x in p.parent.iterdir() if x.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_optimistic_concurrency(self):
        info = self.proj.create_asset("hero", master=solid())
        stale = info["sha256"]
        res = self.proj.save_master("hero", solid(color=(0, 255, 0, 255)), expected_sha256=stale)
        with self.assertRaises(ConflictError) as cm:
            self.proj.save_master("hero", solid(color=(0, 0, 255, 255)), expected_sha256=stale)
        err = cm.exception
        self.assertEqual(err.expected_sha256, stale)
        self.assertEqual(err.actual_sha256, res["sha256"])
        self.assertTrue(err.path.endswith("assets/hero/master.png"))
        self.assertEqual(px(self.master(), (0, 0)), (0, 255, 0, 255))
        # Correct hash succeeds.
        self.proj.save_master("hero", solid(color=(0, 0, 255, 255)), expected_sha256=res["sha256"])


class TestAssets(ProjectTestBase):
    def test_create_get_list(self):
        self.proj.create_asset("hero", draft=solid(color=(1, 2, 3, 255)),
                               provenance={"prompt": "a knight", "seed": 7})
        self.proj.create_asset("blank", size=(4, 6), palette="nes_ember_beast")
        with self.assertRaises(FileExistsError):
            self.proj.create_asset("hero")
        a = self.proj.get_asset("hero")
        self.assertEqual(a["size"], [8, 8])
        self.assertTrue(a["has_draft"])
        self.assertEqual(a["sidecar"]["prompt"], "a knight")
        self.assertEqual(a["sidecar"]["seed"], 7)
        self.assertEqual(a["sidecar"]["sha256"], a["master_sha256"])
        self.assertEqual(a["palette"], "nes_crimson_hero")
        listing = {x["name"]: x for x in self.proj.list_assets()}
        self.assertEqual(set(listing), {"hero", "blank"})
        self.assertEqual(listing["blank"]["size"], [4, 6])
        self.assertEqual(listing["blank"]["palette"], "nes_ember_beast")
        self.assertEqual(listing["blank"]["frame_count"], 0)
        self.assertFalse(listing["blank"]["stale"])

    def test_save_master_update_pins(self):
        self.proj.create_asset("hero", master=solid())
        im = self.master()
        im.putpixel((1, 1), (0, 0, 0, 255))
        im.putpixel((2, 3), (0, 0, 0, 0))
        res = self.proj.save_master("hero", im, actor="human", update_pins=True,
                                    provenance_patch={"lint": {"ok": True}})
        self.assertEqual(res["pins_changed"], 2)
        with Image.open(self.root / "assets/hero/pins.png") as p:
            alpha = np.array(p.convert("RGBA"))[..., 3]
        self.assertEqual({tuple(x) for x in np.argwhere(alpha >= 128)}, {(1, 1), (3, 2)})
        # Second edit merges, already-pinned pixels are not double counted.
        im.putpixel((1, 1), (9, 9, 9, 255))
        im.putpixel((5, 5), (9, 9, 9, 255))
        res2 = self.proj.save_master("hero", im, actor="human", update_pins=True)
        self.assertEqual(res2["pins_changed"], 1)
        with Image.open(self.root / "assets/hero/pins.png") as p:
            self.assertEqual(int((np.array(p.convert("RGBA"))[..., 3] >= 128).sum()), 3)
        self.assertEqual(self.proj.get_asset("hero")["sidecar"]["lint"], {"ok": True})
        # Without update_pins the mask is untouched.
        im.putpixel((7, 7), (9, 9, 9, 255))
        self.proj.save_master("hero", im)
        with Image.open(self.root / "assets/hero/pins.png") as p:
            self.assertEqual(int((np.array(p.convert("RGBA"))[..., 3] >= 128).sum()), 3)

    def test_layer_stack_flatten(self):
        info = self.proj.create_asset("hero", master=solid(color=(0, 0, 0, 0)))
        base = solid(color=(10, 20, 30, 255))
        top = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        top.putpixel((0, 0), (255, 255, 255, 255))
        hidden = solid(color=(99, 99, 99, 255))
        layers = [
            {"id": "base", "name": "Base"},
            {"id": "top", "name": "Top", "opacity": 255},
            {"id": "hidden", "name": "Hidden", "visible": False},
        ]
        res = self.proj.save_layer_stack("hero", layers, {"base": base, "top": top, "hidden": hidden},
                                         expected_sha256=info["sha256"])
        m = self.master()
        self.assertEqual(px(m, (0, 0)), (255, 255, 255, 255))
        self.assertEqual(px(m, (4, 4)), (10, 20, 30, 255))
        lj = json.loads((self.root / "assets/hero/layers/layers.json").read_text())
        self.assertEqual([l["id"] for l in lj], ["base", "top", "hidden"])
        self.assertEqual(lj[0], {"id": "base", "name": "Base", "visible": True, "opacity": 255, "file": "base.png"})
        # Re-save reusing on-disk images, dropping a layer and half-opacity top.
        layers2 = [{"id": "base"}, {"id": "top", "opacity": 0}]
        self.proj.save_layer_stack("hero", layers2, {}, expected_sha256=res["sha256"])
        self.assertEqual(px(self.master(), (0, 0)), (10, 20, 30, 255))
        self.assertFalse((self.root / "assets/hero/layers/hidden.png").exists())
        with self.assertRaises(ConflictError):
            self.proj.save_layer_stack("hero", layers2, {}, expected_sha256=res["sha256"])
        # Undo restores the deleted layer file and previous master.
        self.proj.undo("hero")
        self.assertTrue((self.root / "assets/hero/layers/hidden.png").exists())
        self.assertEqual(px(self.master(), (0, 0)), (255, 255, 255, 255))


class TestOverrides(ProjectTestBase):
    def rig(self, color=(200, 30, 30, 255)):
        im = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        for x in range(2, 6):
            for y in range(2, 6):
                im.putpixel((x, y), color)
        return im

    def test_diff_convention_and_round_trip(self):
        rig = self.rig()
        edited = rig.copy()
        edited.putpixel((0, 0), (1, 2, 3, 255))      # paint on transparent
        edited.putpixel((2, 2), (0, 0, 0, 0))        # erase opaque
        edited.putpixel((3, 3), (50, 60, 70, 128))   # semi-transparent paint
        diff = compute_override_diff(rig, edited)
        self.assertEqual(px(diff, (0, 0)), (1, 2, 3, 255))
        self.assertEqual(px(diff, (2, 2)), ERASE_PIXEL)
        self.assertEqual(px(diff, (3, 3)), (50, 60, 70, 128))
        self.assertEqual(px(diff, (4, 4)), (0, 0, 0, 0))
        self.assertEqual(int((np.array(diff)[..., 3] > 0).sum()), 3)
        composed = compose_frame_with_override(rig, diff)
        np.testing.assert_array_equal(canon(composed), canon(edited))
        self.assertEqual(px(composed, (2, 2)), (0, 0, 0, 0))
        # Transparent pixels with differing RGB are not a diff.
        edited2 = rig.copy()
        edited2.putpixel((0, 0), (77, 77, 77, 0))
        self.assertEqual(int(np.array(compute_override_diff(rig, edited2))[..., 3].sum()), 0)
        with self.assertRaises(ValueError):
            compute_override_diff(rig, solid((4, 4)))

    def test_erase_survives_png_and_regeneration(self):
        self.proj.create_asset("hero", master=solid())
        rig = self.rig()
        edited = rig.copy()
        edited.putpixel((2, 2), (0, 0, 0, 0))
        edited.putpixel((7, 7), (0, 255, 0, 255))
        res = self.proj.save_override("hero", "walk_0", edited, rig, actor="human")
        self.assertEqual((res["pixels"], res["erase_pixels"], res["paint_pixels"]), (2, 1, 1))
        with Image.open(self.root / "assets/hero/overrides/walk_0.png") as ov:
            self.assertEqual(px(ov, (2, 2)), ERASE_PIXEL)

        # Regenerate: rig changed color, and also moved pixel (2,2) under the override.
        new_rig = self.rig(color=(10, 10, 200, 255))
        out = self.proj.record_frames_generated("hero", {"walk_0": new_rig, "walk_1": new_rig}, rig_name="walk")
        rep = out["override_report"]["frames"]["walk_0"]
        self.assertEqual(rep["override_pixels"], 2)
        self.assertTrue(rep["base_known"])
        self.assertEqual(rep["conflict_pixels"], 1)  # (2,2) changed under the erase
        self.assertNotIn("walk_1", out["override_report"]["frames"])
        with Image.open(self.root / "assets/hero/frames/walk_0.png") as f0:
            f0 = f0.convert("RGBA")
            self.assertEqual(px(f0, (2, 2)), (0, 0, 0, 0))
            self.assertEqual(px(f0, (7, 7)), (0, 255, 0, 255))
            self.assertEqual(px(f0, (3, 3)), (10, 10, 200, 255))
        with Image.open(self.root / "assets/hero/frames/walk_1.png") as f1:
            self.assertEqual(px(f1, (2, 2)), (10, 10, 200, 255))

        composed, report = self.proj.apply_overrides("hero", {"walk_1": new_rig})
        self.assertEqual(report["orphaned_overrides"], ["walk_0"])
        self.assertEqual(self.proj.list_assets()[0]["override_count"], 1)

        # Saving an edit identical to the rig removes the override.
        self.proj.save_override("hero", "walk_0", new_rig, new_rig)
        self.assertFalse((self.root / "assets/hero/overrides/walk_0.png").exists())
        self.assertNotIn("overrides", self.proj.get_asset("hero")["sidecar"])

    def test_staleness(self):
        self.proj.create_asset("hero", master=solid())
        self.assertFalse(self.proj.is_frames_stale("hero"))
        self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        self.assertFalse(self.proj.is_frames_stale("hero"))
        self.proj.save_master("hero", solid(color=(1, 1, 1, 255)))
        self.assertTrue(self.proj.is_frames_stale("hero"))
        self.assertTrue(self.proj.list_assets()[0]["stale"])
        self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        self.assertFalse(self.proj.is_frames_stale("hero"))
        (self.root / "assets/hero/rig.json").write_text("{}")
        self.assertTrue(self.proj.is_frames_stale("hero"))
        self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        Image.new("P", (8, 8)).save(self.root / "assets/hero/parts.png")
        self.assertTrue(self.proj.get_asset("hero")["stale"])


class TestHistoryUndoRedo(ProjectTestBase):
    def color(self):
        return px(self.master(), (0, 0))

    def test_undo_redo_across_actors(self):
        red, green, blue = (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)
        self.proj.create_asset("hero", master=solid(color=red), actor="cli")
        self.proj.save_master("hero", solid(color=green), actor="agent",
                              provenance_patch={"prompt": "green knight"})
        self.proj.save_master("hero", solid(color=blue), actor="human")
        self.proj.create_asset("other", master=solid())

        hist = self.proj.history("hero")
        self.assertEqual([e["op"] for e in hist], ["create_asset", "save_master", "save_master"])
        self.assertEqual([e["actor"] for e in hist], ["cli", "agent", "human"])
        e = hist[1]
        for key in ("id", "ts", "actor", "op", "asset", "target_file", "before_sha256",
                    "after_sha256", "snapshot_before", "snapshot_after", "meta"):
            self.assertIn(key, e)
        self.assertEqual(e["target_file"], "assets/hero/master.png")
        self.assertTrue((self.root / e["snapshot_before"]).is_file())
        self.assertTrue((self.root / e["snapshot_after"]).is_file())
        self.assertEqual(len(self.proj.history(limit=2)), 2)
        self.assertEqual(len(self.proj.history()), 4)

        # Human undoes their own edit, then the agent's edit.
        u1 = self.proj.undo("hero", actor="human")
        self.assertEqual(u1["actor"], "human")
        self.assertEqual(self.color(), green)
        u2 = self.proj.undo("hero", actor="human")
        self.assertEqual(u2["actor"], "agent")
        self.assertEqual(self.color(), red)
        self.assertIsNone(self.proj.get_asset("hero")["sidecar"]["prompt"])
        self.assertEqual(self.proj.get_asset("hero")["sidecar"]["sha256"], sha256_file(self.root / "assets/hero/master.png"))

        self.proj.redo("hero", actor="agent")
        self.assertEqual(self.color(), green)
        self.assertEqual(self.proj.get_asset("hero")["sidecar"]["prompt"], "green knight")
        self.proj.redo("hero")
        self.assertEqual(self.color(), blue)
        with self.assertRaises((NothingToUndoError, NothingToRedoError)):
            self.proj.redo("hero")

        # A new edit after undo clears the redo stack.
        self.proj.undo("hero")
        self.proj.save_master("hero", solid(color=(5, 5, 5, 255)), actor="agent")
        with self.assertRaises((NothingToUndoError, NothingToRedoError)):
            self.proj.redo("hero")
        self.proj.undo("hero")
        self.assertEqual(self.color(), green)

        # Other assets are untouched by hero's undo stack.
        self.assertEqual(px(self.master("other"), (0, 0)), (200, 30, 30, 255))
        ops = [x["op"] for x in self.proj.history("hero", limit=0)]
        self.assertEqual(ops.count("undo"), 4)
        self.assertEqual(ops.count("redo"), 2)

    def test_undo_create_and_override(self):
        self.proj.create_asset("hero", master=solid())
        rig = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        edited = rig.copy()
        edited.putpixel((1, 1), (255, 255, 255, 255))
        self.proj.save_override("hero", "f0", edited, rig, actor="agent")
        self.assertIn("f0", self.proj.get_asset("hero")["overrides"])
        self.proj.undo("hero")
        a = self.proj.get_asset("hero")
        self.assertEqual(a["overrides"], [])
        self.assertNotIn("overrides", a["sidecar"])
        self.proj.redo("hero")
        self.assertEqual(self.proj.get_asset("hero")["sidecar"]["overrides"]["f0"]["pixels"], 1)
        self.proj.undo("hero")
        self.proj.undo("hero")  # undo create_asset
        self.assertFalse((self.root / "assets/hero/master.png").exists())
        self.assertFalse((self.root / "assets/hero/master.m8.json").exists())
        self.assertEqual(self.proj.list_assets(), [])
        with self.assertRaises((NothingToUndoError, NothingToRedoError)):
            self.proj.undo("hero")
        self.proj.redo("hero")
        self.assertEqual(self.proj.list_assets()[0]["name"], "hero")

    def test_undo_records_drift(self):
        self.proj.create_asset("hero", master=solid())
        self.proj.save_master("hero", solid(color=(0, 0, 0, 255)))
        # Out-of-band edit not recorded in the journal.
        solid(color=(9, 9, 9, 255)).save(self.root / "assets/hero/master.png")
        res = self.proj.undo("hero")
        self.assertEqual(res["drift"], ["assets/hero/master.png"])
        self.assertEqual(px(self.master(), (0, 0)), (200, 30, 30, 255))

    def test_snapshots_deduplicated(self):
        self.proj.create_asset("hero", master=solid())
        for _ in range(3):
            self.proj.save_master("hero", solid(color=(1, 1, 1, 255)))
            self.proj.save_master("hero", solid())
        snaps = list((self.root / ".mode8/snapshots").glob("*.png"))
        self.assertEqual(len(snaps), 2)

    def test_invalid_actor(self):
        self.proj.create_asset("hero", master=solid())
        with self.assertRaises(ValueError):
            self.proj.save_master("hero", solid(), actor="robot")



class TestSymlinkAndSnapshotHardening(ProjectTestBase):
    """Regressions: symlinked frames/ and untrusted snapshot digests can't escape the project."""

    def rig(self):
        im = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        im.putpixel((3, 3), (200, 30, 30, 255))
        return im

    def test_symlinked_frames_dir_outside_root_is_rejected(self):
        self.proj.create_asset("hero", master=solid())
        outside = self.tmp / "outside"
        outside.mkdir()
        victim = outside / "keep.png"
        solid().save(victim)
        os.symlink(outside, self.root / "assets/hero/frames")
        with self.assertRaises(ValueError):
            self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        self.assertTrue(victim.exists())  # stale-frame cleanup never ran outside the root
        self.assertFalse((outside / "idle_0.png").exists())

    def test_symlinked_frames_dir_inside_root_is_rejected(self):
        self.proj.create_asset("hero", master=solid())
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        solid().save(elsewhere / "keep.png")
        os.symlink(elsewhere, self.root / "assets/hero/frames")
        with self.assertRaises(ValueError):
            self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        self.assertTrue((elsewhere / "keep.png").exists())

    def test_stale_cleanup_skips_symlinked_frame_files(self):
        self.proj.create_asset("hero", master=solid())
        self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        target = self.tmp / "precious.png"
        solid().save(target)
        link = self.root / "assets/hero/frames/old.png"
        os.symlink(target, link)
        self.proj.record_frames_generated("hero", {"idle_1": self.rig()})
        self.assertTrue(target.exists())
        self.assertTrue(link.is_symlink())  # left alone, not unlinked or followed
        self.assertFalse((self.root / "assets/hero/frames/idle_0.png").exists())
        self.assertTrue((self.root / "assets/hero/frames/idle_1.png").exists())

    def test_symlinked_frame_file_is_not_written_through(self):
        self.proj.create_asset("hero", master=solid())
        (self.root / "assets/hero/frames").mkdir()
        target = self.tmp / "precious.png"
        solid().save(target)
        before = target.read_bytes()
        os.symlink(target, self.root / "assets/hero/frames/idle_0.png")
        with self.assertRaises(ValueError):
            self.proj.record_frames_generated("hero", {"idle_0": self.rig()})
        self.assertEqual(target.read_bytes(), before)

    def test_symlinked_master_outside_root_is_rejected(self):
        self.proj.create_asset("hero", master=solid())
        outside = self.tmp / "secret.png"
        solid(color=(1, 2, 3, 255)).save(outside)
        mpath = self.root / "assets/hero/master.png"
        mpath.unlink()
        os.symlink(outside, mpath)
        with self.assertRaises(ValueError):
            self.proj.get_asset("hero")

    def test_invalid_override_base_sha_is_never_used_as_path(self):
        self.proj.create_asset("hero", master=solid())
        rig = self.rig()
        edited = rig.copy()
        edited.putpixel((0, 0), (1, 2, 3, 255))
        self.proj.save_override("hero", "walk_0", edited, rig)
        # Plant a "snapshot" outside the snapshot store and point the sidecar at it.
        decoy = self.root / "decoy.png"
        rig.save(decoy)
        sc_path = self.root / "assets/hero/master.m8.json"
        sc = json.loads(sc_path.read_text())
        for bad in ("../../decoy", "/etc/passwd", "ABC", "0" * 63, None, 5):
            sc["overrides"]["walk_0"]["base_sha256"] = bad
            sc_path.write_text(json.dumps(sc))
            _, rep = self.proj.apply_overrides("hero", {"walk_0": rig})
            self.assertFalse(rep["frames"]["walk_0"]["base_known"], bad)
        self.assertIsNone(self.proj.snapshot_path("../x"))
        self.assertIsNone(self.proj.snapshot_path("a" * 64, ext="/../x"))
        self.assertEqual(self.proj.snapshot_path("a" * 64).name, "a" * 64 + ".png")

    def test_undo_rejects_tampered_snapshot_reference(self):
        self.proj.create_asset("hero", master=solid())
        self.proj.save_master("hero", solid(color=(0, 0, 0, 255)))
        hist = self.root / ".mode8/history.jsonl"
        lines = hist.read_text().splitlines()
        last = json.loads(lines[-1])
        for f in last["files"]:
            f["snapshot_before"] = "mode8.toml"
        lines[-1] = json.dumps(last)
        hist.write_text("\n".join(lines) + "\n")
        with self.assertRaises(ValueError):
            self.proj.undo("hero")
        self.assertEqual(px(self.master(), (0, 0)), (0, 0, 0, 255))


if __name__ == "__main__":
    unittest.main()
