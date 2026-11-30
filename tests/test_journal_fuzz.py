"""Project-wide journal fuzz: every asset-mutating operation, interleaved with undo / redo.

`tests/test_layers.py::TestFuzz` (v0.8) drives the layer-stack operations on ONE flat asset. This
suite extends that to a scaffolded multi-asset project (a platformer starter: animated characters
with frames, tiles, props, UI pieces) and to every journaled write path:

* `Mode8Project`: `save_master` (plain, `update_pins`, `on_layers="flatten"`, refused
  `LayeredAssetError`), `save_override` (frame edits), `create_asset`, `init_layers` / `add_layer` /
  `save_layer` / `set_layer_props` / `reorder_layers` / `delete_layer` / `duplicate_layer` /
  `merge_layer_down` / `flatten_asset_layers`, `transform_layers`, `wrap_shift`;
* the Studio backend's journaled writers (pure Python, no HTTP server): `parts` / `pins` / `draft`
  pixel edits, `frame:<name>` override edits and `palette_swap`;
* `scaffold_project(..., force=True)` (one `starter_reset` entry per starter asset).

Invariants checked after every step (seeded, bounded so the suite stays well under a minute):

1. every layered asset's `master.png` is byte-identical to `flatten_layers(layers.json, layer PNGs)`;
2. a successful op appends exactly one journal entry per asset it touched; a refused op none;
3. a stale `expected_sha256` raises `ConflictError` and leaves the whole project tree (journal,
   snapshots, assets) byte-identical;
4. undo / redo never report `drift` (no write path changes journaled files behind the journal's back).

At the end every asset is undone all the way (its full done-stack) -- the `assets/` tree must equal
the initial tree byte for byte -- and then redone the same number of steps, which must restore the
end state byte for byte. "Tree" means the regular files under `assets/` with the sidecar compared
minus its bookkeeping keys (`sha256`, `updated_at`), exactly like the v0.8 fuzz test; empty
directories (e.g. an `overrides/` left behind once its last override is undone) are not compared.
Un-journaled derived writes (`record_frames_generated` when Studio re-renders a rig) are not part
of the operation mix: they are documented as derived data, recomputable from the journaled inputs.
"""
from __future__ import annotations

import base64
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8.project import (
    ConflictError,
    LayeredAssetError,
    Mode8Project,
    flatten_layers,
    png_bytes,
    sha256_file,
)
from mode8.starters import scaffold_project

try:  # the Studio backend class is plain Python, but its module imports starlette
    from mode8.studio.app import Studio
except ImportError:  # pragma: no cover - core-only install
    Studio = None

TEMPLATE = "platformer"
# A cross-section of the starter kinds: animated characters (frames), a tile, a prop and a UI piece
# with state frames. Assets created during the run join the pool.
FUZZ_ASSETS = ["hero", "slime", "wall", "torch", "ui_button"]  # frames: hero 9, torch 2, ui_button 4 (BC15 names)
SWAP_PALETTES = ["nes_crimson_hero", "nes_cobalt_brick", "gameboy_dmg", "nes_master_gothic"]
STALE = "0" * 64


def _rand_image(rng: np.random.Generator, size: tuple[int, int], density: float = 0.5) -> Image.Image:
    w, h = size
    a = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
    mask = rng.random((h, w)) < density
    a[~mask] = 0
    a[mask & (rng.random((h, w)) < 0.6), 3] = 255
    return Image.fromarray(a, "RGBA")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


_PRISTINE: list[str] = []  # [temp dir holding one clean scaffold of TEMPLATE], made once per module run


def _pristine() -> Path:
    """A clean `scaffold_project(TEMPLATE)` made once (2-4 s); tests start from byte-identical copies of it."""
    if not _PRISTINE:
        tmp = tempfile.mkdtemp(prefix="mode8-jfuzz-pristine-")
        try:
            with mock.patch("os.fsync", lambda fd: None):
                scaffold_project(Path(tmp) / "proj", TEMPLATE)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        _PRISTINE.append(tmp)
    return Path(_PRISTINE[0]) / "proj"


def tearDownModule() -> None:  # noqa: N802 - unittest hook
    while _PRISTINE:
        shutil.rmtree(_PRISTINE.pop(), ignore_errors=True)


class JournalFuzzBase(unittest.TestCase):
    def setUp(self) -> None:
        # Durability (fsync) is not what this suite checks; skipping it keeps the run short on slow disks.
        # Every write still goes through the real atomic temp-file + rename.
        fsync = mock.patch("os.fsync", lambda fd: None)
        fsync.start()
        self.addCleanup(fsync.stop)
        self._tmp = tempfile.mkdtemp(prefix="mode8-jfuzz-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.root = Path(self._tmp) / "proj"
        # A copy of one clean scaffold (journal, snapshots and all): the same tree a fresh
        # `scaffold_project(self.root, TEMPLATE)` writes, without re-rendering the starter per test.
        shutil.copytree(_pristine(), self.root, symlinks=True)
        self.proj = Mode8Project(self.root)
        self.studio = None
        if Studio is not None:
            self.studio = Studio(self.proj, comfy_url="http://127.0.0.1:9")
            self.addCleanup(self.studio.jobs.shutdown)

    # -- observation ------------------------------------------------------------------
    def assets_tree(self) -> dict:
        out: dict = {}
        adir = self.root / "assets"
        for p in sorted(adir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(adir).as_posix()
            if p.name == "master.m8.json":
                sc = json.loads(p.read_text(encoding="utf-8"))
                sc.pop("sha256", None)
                sc.pop("updated_at", None)
                out[rel] = sc
            else:
                out[rel] = p.read_bytes()
        return out

    def full_tree(self) -> dict:
        """Every regular file of the project, raw bytes (journal + snapshots included)."""
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in sorted(self.root.rglob("*")) if p.is_file() and p.name != "lock"}

    def entries(self) -> int:
        return len(self.proj.history(limit=0))

    def live_assets(self) -> list[str]:
        return [a["name"] for a in self.proj.list_assets()]

    def master_size(self, name: str) -> tuple[int, int]:
        with Image.open(self.root / "assets" / name / "master.png") as im:
            return im.size

    def assert_layers_flatten(self, name: str, msg: str = "") -> None:
        adir = self.root / "assets" / name
        lj = adir / "layers" / "layers.json"
        if not lj.exists():
            self.assertIsNone(self.proj.get_layers(name), msg)
            self.assertFalse((adir / "layers").exists() and any((adir / "layers").glob("*.png")), msg)
            return
        doc = json.loads(lj.read_text(encoding="utf-8"))
        layers = doc["layers"] if isinstance(doc, dict) else doc
        images = {}
        for layer in layers:
            with Image.open(adir / "layers" / layer["file"]) as im:
                images[layer["id"]] = im.convert("RGBA")
        self.assertEqual(png_bytes(flatten_layers(layers, images)), (adir / "master.png").read_bytes(),
                         f"{msg}: {name} master != flatten(stack)")
        on_disk = sorted(p.name for p in (adir / "layers").glob("*.png"))
        self.assertEqual(on_disk, sorted(l["file"] for l in layers), msg)

    def done_counts(self) -> dict[str, int]:
        """``{asset: len(done stack)}`` for every asset dir, replaying the journal once
        (the same undo/redo stack rules as ``Mode8Project._undo_state``)."""
        done: dict[str, list[str]] = {}
        redo: dict[str, list[str]] = {}
        for e in self.proj._read_history():
            a = e.get("asset")
            d, r = done.setdefault(a, []), redo.setdefault(a, [])
            m = e.get("meta") or {}
            if e.get("op") == "undo":
                if d and d[-1] == m.get("undoes"):
                    r.append(d.pop())
            elif e.get("op") == "redo":
                if r and r[-1] == m.get("redoes"):
                    d.append(r.pop())
            else:
                d.append(e["id"])
                r.clear()
        return {x.name: len(done.get(x.name, [])) for x in sorted((self.root / "assets").iterdir()) if x.is_dir()}


class TestJournalFuzz(JournalFuzzBase):
    SEEDS = (3, 17)
    STEPS = 110

    def test_seeded_fuzz(self) -> None:
        # (setUp skips fsync: durability is not what this suite checks.)
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                if seed != self.SEEDS[0]:
                    self.setUp()
                self._run(seed)

    # -- one seeded run ------------------------------------------------------------------
    def _run(self, seed: int) -> None:
        rnd = random.Random(seed)
        rng = np.random.default_rng(seed)
        start_assets = self.assets_tree()
        start_cfg = (self.root / "mode8.toml").read_bytes()
        baseline_done = self.done_counts()  # the scaffold's own create_asset entries stay done
        pool = list(FUZZ_ASSETS)
        created = 0
        resets = 0
        ops_seen: set[str] = set()
        conflicts = 0
        for step in range(self.STEPS):
            name = rnd.choice(pool)
            layers = self.proj.get_layers(name)
            ids = [l["id"] for l in layers] if layers else []
            msha = sha256_file(self.root / "assets" / name / "master.png")
            size = self.master_size(name)
            frames = self.proj.get_asset(name)["frames"]

            choices = ["save_master", "save_master_pins", "wrap", "transform", "add", "undo", "undo", "redo",
                       "create_rare", "reset_rare"]
            if layers is None:
                choices += ["init"]
            else:
                choices += ["save_layer", "save_layer", "props", "reorder", "dup", "delete", "merge",
                            "flatten", "save_master_flatten", "save_master_refused"]
            if frames:
                choices += ["override", "override"]
            if self.studio is not None:
                choices += ["parts", "pins", "draft", "palette_swap"]
                if frames:
                    choices += ["studio_frame"]
            op = rnd.choice(choices)
            if op == "create_rare" and (rnd.random() > 0.3 or created >= 3):
                op = "undo"
            if op == "reset_rare" and (rnd.random() > 0.25 or resets >= 2):
                op = "redo"

            # Invariant 3: a stale expected hash is refused and writes nothing at all.
            if op in ("save_master", "wrap", "transform", "add", "save_layer", "props", "reorder", "dup",
                      "flatten", "init", "palette_swap") and rnd.random() < 0.12:
                before = self.full_tree()
                with self.assertRaises(ConflictError, msg=f"step {step} {op} stale"):
                    self._apply(op, name, STALE, size, ids, layers, frames, rnd, rng)
                self.assertEqual(self.full_tree(), before, f"step {step} {op}: refused op wrote")
                conflicts += 1
                continue

            n = self.entries()
            done_before = self.done_counts()
            expect = 1
            if op in ("undo", "redo"):
                # (`done_before` is this step's journal state: nothing was written since it was read.)
                targets = [a for a in done_before
                           if (self.proj.can_undo(a) if op == "undo" else self.proj.can_redo(a))]
                # Never undo the scaffold's own creation entries: the run starts from that tree.
                if op == "undo":
                    targets = [a for a in targets if done_before[a] > baseline_done.get(a, 0)]
                if not targets:
                    continue
                target = rnd.choice(targets)
                res = self.proj.undo(target) if op == "undo" else self.proj.redo(target)
                self.assertEqual(res["drift"], [], f"step {step} {op} {target}: journal drift")
            elif op == "create_rare":
                created += 1
                new = f"made_{seed}_{created}"
                self.proj.create_asset(new, master=_rand_image(rng, (16, 16), 0.6), actor="agent")
                pool.append(new)
            elif op == "reset_rare":
                resets += 1
                rep = scaffold_project(self.root, TEMPLATE, force=True)
                expect = len(rep["reset"])
                self.assertEqual(rep["skipped"], [])
            else:
                try:
                    noop = self._apply(op, name, msha, size, ids, layers, frames, rnd, rng)
                    if noop:
                        expect = 0
                except ValueError as exc:
                    if isinstance(exc, LayeredAssetError):
                        self.assertEqual(op, "save_master_refused")
                    else:
                        self.assertRegex(str(exc), "last remaining|bottom layer|maximum", f"step {step} {op}")
                    expect = 0
            ops_seen.add(op)
            self.assertEqual(self.entries(), n + expect, f"step {step} {op} {name}: one entry per touched asset")
            if op not in ("undo", "redo") and expect:
                after = self.done_counts()
                grew = {a for a in after if after[a] > done_before.get(a, 0)}
                self.assertEqual(len(grew), expect, f"step {step} {op}")
            for a in self.live_assets():
                self.assert_layers_flatten(a, f"seed {seed} step {step} {op}")

        self.assertGreaterEqual(len(ops_seen), 18, sorted(ops_seen))
        self.assertGreater(conflicts, 0)
        end_assets = self.assets_tree()
        counts = self.done_counts()
        # Undo everything the run did (above the scaffold baseline), asset by asset.
        for a, n_done in counts.items():
            for _ in range(n_done - baseline_done.get(a, 0)):
                res = self.proj.undo(a)
                self.assertEqual(res["drift"], [], f"undo-all {a}")
        self.assertEqual(self.assets_tree(), start_assets, f"seed {seed}: undo-all != initial tree")
        self.assertEqual((self.root / "mode8.toml").read_bytes(), start_cfg)
        for a, n_done in counts.items():
            for _ in range(n_done - baseline_done.get(a, 0)):
                res = self.proj.redo(a)
                self.assertEqual(res["drift"], [], f"redo-all {a}")
        self.assertEqual(self.assets_tree(), end_assets, f"seed {seed}: redo-all != end tree")
        for a in self.live_assets():
            self.assert_layers_flatten(a, "after redo-all")

    # -- operation dispatch ----------------------------------------------------------------
    def _apply(self, op, name, msha, size, ids, layers, frames, rnd, rng) -> bool:
        """Run one op; returns True for a documented no-op (nothing journaled)."""
        p = self.proj
        flip = lambda im: im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)  # noqa: E731
        if op == "save_master":
            on_layers = "flatten" if layers is not None else "error"
            p.save_master(name, _rand_image(rng, size, rnd.random()), expected_sha256=msha, on_layers=on_layers,
                          actor=rnd.choice(["human", "agent", "cli"]))
        elif op == "save_master_pins":
            p.save_master(name, _rand_image(rng, size, rnd.random()), expected_sha256=msha, update_pins=True,
                          on_layers="flatten")
        elif op == "save_master_flatten":
            p.save_master(name, _rand_image(rng, size), expected_sha256=msha, on_layers="flatten")
        elif op == "save_master_refused":
            p.save_master(name, _rand_image(rng, size), expected_sha256=msha)  # raises LayeredAssetError
        elif op == "wrap":
            res = p.wrap_shift(name, rnd.randint(-9, 9), rnd.choice([0, -2, 3, size[1]]), expected_sha256=msha)
            return bool(res["noop"])
        elif op == "transform":
            p.transform_layers(name, flip, "flip_h", expected_sha256=msha)
        elif op == "init":
            p.init_layers(name, expected_sha256=msha)
        elif op == "add":
            img = _rand_image(rng, size, rnd.random()) if rnd.random() < 0.7 else None
            idx = rnd.randint(0, len(ids)) if layers and rnd.random() < 0.5 else None
            p.add_layer(name, img, index=idx, visible=rnd.random() < 0.85,
                        opacity=rnd.choice([0, 64, 128, 255, 255]), expected_sha256=msha)
        elif op == "save_layer":
            lid = rnd.choice(ids)
            lsha = next(l["sha256"] for l in layers if l["id"] == lid)
            p.save_layer(name, lid, _rand_image(rng, size, rnd.random()), expected_layer_sha256=lsha,
                         update_pins=rnd.random() < 0.4, expected_sha256=msha)
        elif op == "props":
            p.set_layer_props(name, rnd.choice(ids), visible=rnd.random() < 0.7, opacity=rnd.randint(0, 255),
                              layer_name=f"L{rnd.randint(0, 99)}", expected_sha256=msha)
        elif op == "reorder":
            order = ids[:]
            rnd.shuffle(order)
            p.reorder_layers(name, order, expected_sha256=msha)
        elif op == "dup":
            p.duplicate_layer(name, rnd.choice(ids), expected_sha256=msha)
        elif op == "delete":
            p.delete_layer(name, rnd.choice(ids), expected_sha256=msha)
        elif op == "merge":
            p.merge_layer_down(name, rnd.choice(ids), expected_sha256=msha)
        elif op == "flatten":
            p.flatten_asset_layers(name, expected_sha256=msha)
        elif op == "override":
            frame = rnd.choice(frames)
            with Image.open(self.root / "assets" / name / "frames" / f"{frame}.png") as im:
                rig = im.convert("RGBA")
            edited = np.array(rig)
            if rnd.random() < 0.85:
                ys = rng.integers(0, rig.height, 6)
                xs = rng.integers(0, rig.width, 6)
                edited[ys, xs] = rng.integers(0, 256, (6, 4), dtype=np.uint8) | np.array([0, 0, 0, 255], np.uint8)
            p.save_override(name, frame, Image.fromarray(edited, "RGBA"), rig, actor="human")
        elif op == "studio_frame":
            frame = rnd.choice(frames)
            rig = self.studio.rig_frame(name, frame)
            edited = np.array(rig)
            edited[rng.integers(0, rig.height), rng.integers(0, rig.width)] = (1, 2, 3, 255)
            self.studio.put_pixels(name, f"frame:{frame}", {"width": rig.width, "height": rig.height,
                                                             "rgba_b64": _b64(edited.tobytes())})
        elif op == "parts":
            w, h = size
            labels = rng.integers(0, 4, (h, w), dtype=np.uint8)
            self.studio.put_pixels(name, "parts", {"width": w, "height": h, "parts_b64": _b64(labels.tobytes())})
        elif op == "pins":
            w, h = size
            pins = np.zeros((h, w, 4), dtype=np.uint8)
            pins[rng.random((h, w)) < 0.2] = 255
            self.studio.put_pixels(name, "pins", {"width": w, "height": h, "rgba_b64": _b64(pins.tobytes())})
        elif op == "draft":
            w, h = size
            self.studio.put_pixels(name, "draft", {"width": w, "height": h,
                                                   "rgba_b64": _b64(_rand_image(rng, size).tobytes())})
        elif op == "palette_swap":
            self.studio.palette_swap(name, {"palette": rnd.choice(SWAP_PALETTES), "expected_sha256": msha})
        else:  # pragma: no cover - table error
            raise AssertionError(op)
        return False


class TestStarterResetUndo(JournalFuzzBase):
    """`scaffold_project(force=True)` is one undoable entry per asset -- frames included."""

    def test_undo_reset_restores_user_frames_and_staleness(self) -> None:
        p = self.proj
        hero = self.root / "assets" / "hero"
        size = self.master_size("hero")
        rng = np.random.default_rng(5)
        # The user edits the master and paints over a frame (an override).
        p.save_master("hero", _rand_image(rng, size, 0.8), actor="human")
        frame = p.get_asset("hero")["frames"][0]
        with Image.open(hero / "frames" / f"{frame}.png") as im:
            rig = im.convert("RGBA")
        edited = np.array(rig)
        edited[0, 0] = (9, 9, 9, 255)
        p.save_override("hero", frame, Image.fromarray(edited, "RGBA"), rig)
        user = self.assets_tree()
        user_stale = p.is_frames_stale("hero")

        rep = scaffold_project(self.root, TEMPLATE, force=True)
        self.assertIn("hero", rep["reset"])
        reset = self.assets_tree()
        self.assertFalse(p.is_frames_stale("hero"))
        self.assertEqual(p.get_asset("hero")["overrides"], [])

        res = p.undo("hero")
        self.assertEqual(res["op"], "starter_reset")
        self.assertEqual(res["drift"], [])
        # Every file of the asset -- frames included -- is back, and staleness is what it was.
        self.assertEqual({k: v for k, v in self.assets_tree().items() if k.startswith("hero/")},
                         {k: v for k, v in user.items() if k.startswith("hero/")})
        self.assertEqual(p.is_frames_stale("hero"), user_stale)
        p.redo("hero")
        self.assertEqual({k: v for k, v in self.assets_tree().items() if k.startswith("hero/")},
                         {k: v for k, v in reset.items() if k.startswith("hero/")})
        self.assertFalse(p.is_frames_stale("hero"))

    def test_recreate_after_undone_creation_drops_leftover_frames(self) -> None:
        p = self.proj
        torch = self.root / "assets" / "torch"
        self.assertTrue(p.get_asset("torch")["frames"])
        p.undo("torch")  # the scaffold's create_asset; its derived frames were written outside it
        self.assertFalse((torch / "master.png").exists())
        leftovers = self.assets_tree()
        p.create_asset("torch", master=_rand_image(np.random.default_rng(2), (10, 22)))
        got = p.get_asset("torch")
        self.assertEqual(got["frames"], [])
        self.assertFalse(got["stale"])
        self.assertNotIn("frames", got["sidecar"])
        res = p.undo("torch")
        self.assertEqual(res["drift"], [])
        self.assertEqual(self.assets_tree(), leftovers)

    def test_reset_frames_equal_a_clean_scaffold(self) -> None:
        clean = Path(self._tmp) / "clean"
        shutil.copytree(_pristine(), clean, symlinks=True)  # a clean `scaffold_project(clean, TEMPLATE)`
        self.proj.save_master("hero", _rand_image(np.random.default_rng(1), self.master_size("hero")))
        scaffold_project(self.root, TEMPLATE, force=True)
        for d in ("hero/frames", "torch/frames", "ui_button/frames"):
            got = {p.name: p.read_bytes() for p in sorted((self.root / "assets" / d).glob("*.png"))}
            want = {p.name: p.read_bytes() for p in sorted((clean / "assets" / d).glob("*.png"))}
            self.assertTrue(want, d)
            self.assertEqual(got, want, d)
        sc = self.proj._read_sidecar("hero")["frames"]
        sc_clean = Mode8Project(clean)._read_sidecar("hero")["frames"]
        for k in ("generated_at",):
            sc.pop(k)
            sc_clean.pop(k)
        self.assertEqual(sc, sc_clean)


if __name__ == "__main__":
    unittest.main()
