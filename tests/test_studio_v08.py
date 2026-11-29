"""Offline tests for the v0.8 Studio backend: layers API, atomic wrap-shift, ``on_layers`` 409s,
quality lint, emission presets and the layered Aseprite export (mode8.studio.layers_api / app)."""
from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

try:  # shared Studio test harness + mock image backend
    from tests import test_studio as ts
except ImportError:  # pragma: no cover - run from inside tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_studio as ts  # type: ignore[no-redef]

from mode8.aseprite import read_aseprite  # noqa: E402
from mode8.pixelize import load_palette, resolve_palette  # noqa: E402
from mode8.project import flatten_layers, sha256_file  # noqa: E402

H = ts.H
BONE = resolve_palette("nes_bone_knight")


def _b64(arr: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(arr, dtype=np.uint8).tobytes()).decode("ascii")


def _pix(res: dict) -> np.ndarray:
    raw = base64.b64decode(res["rgba_b64"])
    return np.frombuffer(raw, dtype=np.uint8).reshape(res["height"], res["width"], 4).copy()


def _png_arr(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.array(im.convert("RGBA"))


class _V08Case(ts._StudioCase):
    with_comfy = False

    # -- request helpers ----------------------------------------------------------
    def patch(self, path: str, body: dict):
        return self.client.patch(path, headers=H, json=body)

    def delete(self, path: str, body: dict | None = None, **kw):
        if body is None:
            return self.client.delete(path, headers=H, **kw)
        return self.client.request("DELETE", path, headers=H, json=body, **kw)

    def ok(self, r, status: int = 200) -> dict:
        self.assertEqual(r.status_code, status, r.text)
        res = r.json()
        self.assertTrue(res.get("ok", True), res)
        return res

    def master_sha(self, name: str = "hero") -> str:
        return sha256_file(self.root / "assets" / name / "master.png")

    def history_len(self, name: str = "hero") -> int:
        return len(self.get(f"/api/assets/{name}/history?limit=500").json()["entries"])

    def assert_master_is_flatten(self, name: str = "hero") -> None:
        """master.png must equal flatten_layers(stack) whenever the asset is layered."""
        p = self.project
        stack = p.get_layers(name)
        master = _png_arr(self.root / "assets" / name / "master.png")
        if stack is None:
            self.assertFalse((self.root / "assets" / name / "layers" / "layers.json").exists())
            return
        images = {}
        for layer in stack:
            with Image.open(self.root / "assets" / name / "layers" / layer["file"]) as im:
                images[layer["id"]] = im.convert("RGBA")
        np.testing.assert_array_equal(master, np.array(flatten_layers(stack, images)))

    def assert_mutation(self, res: dict) -> None:
        for key in ("ok", "layers", "sha256", "previous_sha256", "entry_id", "can_undo", "can_redo", "stale", "lint"):
            self.assertIn(key, res)
        self.assertEqual(res["sha256"], self.master_sha())
        self.assertTrue(res["can_undo"])

    def layered_hero(self, create: bool = True) -> tuple[str, np.ndarray]:
        """A knight asset with a 2-layer stack: ``base`` + ``layer-1`` holding a 2x2 patch."""
        if create:
            self.create()
        res = self.ok(self.post("/api/assets/hero/layers", {"name": "Ink"}))
        lid = res["layer_id"]
        w, h = self.project.get_asset("hero")["size"]
        arr = np.zeros((h, w, 4), dtype=np.uint8)
        arr[1:3, 1:3] = (255, 0, 0, 255)
        self.ok(self.put(f"/api/assets/hero/pixels/layer:{lid}", {"width": w, "height": h, "rgba_b64": _b64(arr)}))
        return lid, arr


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class TestLayerRoutesAuth(_V08Case):
    def test_every_new_route_requires_token(self) -> None:
        self.create()
        routes = [
            ("GET", "/api/assets/hero/layers"),
            ("POST", "/api/assets/hero/layers"),
            ("PATCH", "/api/assets/hero/layers/base"),
            ("DELETE", "/api/assets/hero/layers/base"),
            ("POST", "/api/assets/hero/layers/reorder"),
            ("POST", "/api/assets/hero/layers/base/duplicate"),
            ("POST", "/api/assets/hero/layers/base/merge-down"),
            ("POST", "/api/assets/hero/layers/flatten"),
            ("GET", "/api/assets/hero/pixels/layer:base"),
            ("PUT", "/api/assets/hero/pixels/layer:base"),
            ("POST", "/api/assets/hero/wrap-shift"),
            ("GET", "/api/assets/hero/lint?quality=1"),
            ("POST", "/api/assets/hero/lint-fix"),
        ]
        before = self.master_sha()
        for method, path in routes:
            for headers in ({}, {"X-Mode8-Token": "wrong"}):
                r = self.client.request(method, path, headers=headers, json={"dx": 1, "dy": 1})
                self.assertEqual(r.status_code, 401, (method, path, headers))
                self.assertFalse(r.json()["ok"])
            r = self.client.request(method, path, headers={**H, "Host": "evil.example"}, json={})
            self.assertEqual(r.status_code, 403, (method, path))
        self.assertEqual(self.master_sha(), before)
        self.assertIsNone(self.project.get_layers("hero"))
        self.assertEqual(self.history_len(), 1)  # only the create


# ---------------------------------------------------------------------------
# Layers CRUD
# ---------------------------------------------------------------------------

class TestLayersCrud(_V08Case):
    def test_full_crud_keeps_master_equal_to_flatten(self) -> None:
        self.create()
        r = self.ok(self.get("/api/assets/hero/layers"))
        self.assertIsNone(r["layers"])
        self.assertEqual(r["master_sha256"], self.master_sha())
        self.assertIsNone(self.get("/api/assets/hero").json()["layers"])
        original = _png_arr(self.root / "assets/hero/master.png")
        h, w = original.shape[:2]

        # add (auto-init): base + blank layer on top
        res = self.ok(self.post("/api/assets/hero/layers", {"name": "Ink", "expected_sha256": self.master_sha()}))
        self.assert_mutation(res)
        lid = res["layer_id"]
        self.assertEqual([l["id"] for l in res["layers"]], ["base", lid])
        self.assertEqual(res["layers"][1]["name"], "Ink")
        np.testing.assert_array_equal(_png_arr(self.root / "assets/hero/master.png"), original)
        self.assert_master_is_flatten()
        self.assertEqual([l["id"] for l in self.get("/api/assets/hero").json()["layers"]], ["base", lid])

        # PUT / GET layer pixels
        got = self.ok(self.get(f"/api/assets/hero/pixels/layer:{lid}"))
        self.assertEqual((got["width"], got["height"]), (w, h))
        self.assertFalse(_pix(got)[..., 3].any())
        self.assertEqual(got["master_sha256"], self.master_sha())
        layer_sha = got["sha256"]
        ink = np.zeros((h, w, 4), dtype=np.uint8)
        ink[0:2, 0:3] = (10, 200, 30, 255)
        put = self.ok(self.put(f"/api/assets/hero/pixels/layer:{lid}", {
            "width": w, "height": h, "rgba_b64": _b64(ink), "expected_sha256": self.master_sha(),
            "expected_layer_sha256": layer_sha}))
        for key in ("sha256", "layer_sha256", "master_sha256", "layers", "entry_id", "can_undo", "can_redo",
                    "stale", "lint"):
            self.assertIn(key, put)
        self.assertEqual(put["sha256"], put["layer_sha256"])
        self.assertEqual(put["master_sha256"], self.master_sha())
        self.assertEqual(put["layer_sha256"], sha256_file(self.root / f"assets/hero/layers/{lid}.png"))
        got = self.ok(self.get(f"/api/assets/hero/pixels/layer:{lid}"))
        np.testing.assert_array_equal(_pix(got), ink)
        self.assertEqual(got["sha256"], put["layer_sha256"])
        self.assert_master_is_flatten()
        img = self.get(f"/api/assets/hero/image/layer:{lid}")
        self.assertEqual(img.status_code, 200)
        self.assertEqual(img.headers["content-type"], "image/png")

        # PATCH rename / visible / opacity
        res = self.ok(self.patch(f"/api/assets/hero/layers/{lid}", {"name": "Ink 2", "visible": False}))
        self.assert_mutation(res)
        self.assertEqual(res["layer_id"], lid)
        self.assertEqual((res["layers"][1]["name"], res["layers"][1]["visible"]), ("Ink 2", False))
        np.testing.assert_array_equal(_png_arr(self.root / "assets/hero/master.png"), original)
        self.assert_master_is_flatten()
        res = self.ok(self.patch(f"/api/assets/hero/layers/{lid}", {"visible": True, "opacity": 128}))
        self.assertEqual(res["layers"][1]["opacity"], 128)
        self.assert_master_is_flatten()

        # duplicate (copy lands just above the source)
        res = self.ok(self.post(f"/api/assets/hero/layers/{lid}/duplicate", {}))
        self.assert_mutation(res)
        dup = res["layer_id"]
        self.assertEqual([l["id"] for l in res["layers"]], ["base", lid, dup])
        self.assert_master_is_flatten()

        # add with above / below anchors
        res = self.ok(self.post("/api/assets/hero/layers", {"name": "Under", "layer_id": "under", "position": f"below:{lid}"}))
        self.assertEqual([l["id"] for l in res["layers"]], ["base", "under", lid, dup])
        res = self.ok(self.post("/api/assets/hero/layers", {"name": "Over", "layer_id": "over", "position": "above:base"}))
        self.assertEqual([l["id"] for l in res["layers"]], ["base", "over", "under", lid, dup])
        top = np.zeros((h, w, 4), dtype=np.uint8)
        top[h - 1, w - 1] = (1, 2, 3, 255)
        res = self.ok(self.post("/api/assets/hero/layers", {"layer_id": "top", "width": w, "height": h,
                                                            "rgba_b64": _b64(top), "opacity": 200}))
        self.assertEqual(res["layers"][-1]["id"], "top")
        self.assertEqual(res["layers"][-1]["opacity"], 200)
        self.assert_master_is_flatten()

        # reorder
        order = ["base", lid, dup, "under", "over", "top"]
        res = self.ok(self.post("/api/assets/hero/layers/reorder", {"order": order}))
        self.assert_mutation(res)
        self.assertEqual([l["id"] for l in res["layers"]], order)
        self.assert_master_is_flatten()

        # merge-down: dup into lid (lid survives)
        res = self.ok(self.post(f"/api/assets/hero/layers/{dup}/merge-down", {}))
        self.assert_mutation(res)
        self.assertEqual(res["layer_id"], lid)
        self.assertEqual([l["id"] for l in res["layers"]], ["base", lid, "under", "over", "top"])
        self.assert_master_is_flatten()

        # delete (body-less, expected sha as query param)
        res = self.ok(self.delete(f"/api/assets/hero/layers/under?expected_sha256={self.master_sha()}"))
        self.assert_mutation(res)
        self.assertEqual([l["id"] for l in res["layers"]], ["base", lid, "over", "top"])
        self.assertFalse((self.root / "assets/hero/layers/under.png").exists())
        self.assert_master_is_flatten()
        res = self.ok(self.delete("/api/assets/hero/layers/over", {"actor": "agent"}))
        self.assertEqual(self.project.history("hero", limit=1)[-1]["actor"], "agent")
        self.assert_master_is_flatten()

        # flatten
        flat_before = _png_arr(self.root / "assets/hero/master.png")
        res = self.ok(self.post("/api/assets/hero/layers/flatten", {}))
        self.assert_mutation(res)
        self.assertIsNone(res["layers"])
        self.assertIsNone(self.ok(self.get("/api/assets/hero/layers"))["layers"])
        self.assertFalse((self.root / "assets/hero/layers").exists())
        np.testing.assert_array_equal(_png_arr(self.root / "assets/hero/master.png"), flat_before)
        self.assert_master_is_flatten()

        # one undo restores the whole stack
        self.ok(self.post("/api/assets/hero/undo", {}))
        self.assertEqual([l["id"] for l in self.project.get_layers("hero")], ["base", lid, "top"])
        self.assert_master_is_flatten()

    def test_layer_errors(self) -> None:
        self.create()
        w, h = self.project.get_asset("hero")["size"]
        # not layered yet: layer-addressed and stack-wide routes are 404 (NotFoundError: no layer stack)
        self.assertEqual(self.patch("/api/assets/hero/layers/base", {"name": "x"}).status_code, 404)
        self.assertEqual(self.get("/api/assets/hero/pixels/layer:base").status_code, 404)
        self.assertEqual(self.post("/api/assets/hero/layers/flatten", {}).status_code, 404)  # no layer stack: NotFoundError (as on the CLI and MCP)
        # unknown asset
        self.assertEqual(self.get("/api/assets/nope/layers").status_code, 404)
        self.assertEqual(self.post("/api/assets/nope/layers", {}).status_code, 404)
        self.assertEqual(self.post("/api/assets/nope/wrap-shift", {"dx": 1}).status_code, 404)
        # unknown anchor -> 404 before anything is written
        self.assertEqual(self.post("/api/assets/hero/layers", {"position": "above:ghost"}).status_code, 404)
        self.assertIsNone(self.project.get_layers("hero"))
        lid = self.ok(self.post("/api/assets/hero/layers", {}))["layer_id"]
        n = self.history_len()
        for r in (self.patch("/api/assets/hero/layers/ghost", {"name": "x"}),
                  self.delete("/api/assets/hero/layers/ghost"),
                  self.post("/api/assets/hero/layers/ghost/duplicate", {}),
                  self.post("/api/assets/hero/layers/ghost/merge-down", {}),
                  self.get("/api/assets/hero/pixels/layer:ghost"),
                  self.put("/api/assets/hero/pixels/layer:ghost",
                           {"width": w, "height": h, "rgba_b64": _b64(np.zeros((h, w, 4)))}),
                  self.post("/api/assets/hero/layers", {"position": "below:ghost"})):
            self.assertEqual(r.status_code, 404, r.text)
        # strict layer ids (no dots / traversal) -> 400
        for kind in ("layer:a.b", "layer:..", "layer:", "layer:" + "x" * 65):
            self.assertEqual(self.get(f"/api/assets/hero/pixels/{kind}").status_code, 400, kind)
        self.assertIn(self.get("/api/assets/hero/pixels/layer:..%2F..%2Fmaster").status_code, (400, 404))
        self.assertEqual(self.post("/api/assets/hero/layers", {"layer_id": "../evil"}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/layers", {"position": "sideways"}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/layers", {"position": "top", "index": 0}).status_code, 400)
        # invalid values -> 400
        self.assertEqual(self.patch(f"/api/assets/hero/layers/{lid}", {"opacity": 300}).status_code, 400)
        self.assertEqual(self.patch(f"/api/assets/hero/layers/{lid}", {"opacity": True}).status_code, 400)
        self.assertEqual(self.patch(f"/api/assets/hero/layers/{lid}", {}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/layers", {"opacity": -1}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/layers", {"layer_id": lid}).status_code, 400)  # duplicate id
        self.assertEqual(self.post("/api/assets/hero/layers/base/merge-down", {}).status_code, 400)  # bottom
        self.assertEqual(self.post("/api/assets/hero/layers/reorder", {"order": ["base"]}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/layers/reorder", {"order": "base"}).status_code, 400)
        self.assertEqual(self.put(f"/api/assets/hero/pixels/layer:{lid}",
                                  {"width": 1, "height": 1, "rgba_b64": _b64(np.zeros((1, 1, 4)))}).status_code, 400)
        self.assertEqual(self.history_len(), n)
        # deleting the last layer -> 400
        self.ok(self.delete(f"/api/assets/hero/layers/{lid}"))
        self.assertEqual(self.delete("/api/assets/hero/layers/base").status_code, 400)
        # too many layers -> 400
        for _ in range(31):
            self.ok(self.post("/api/assets/hero/layers", {}))
        self.assertEqual(len(self.project.get_layers("hero")), 32)
        self.assertEqual(self.post("/api/assets/hero/layers", {}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/layers/base/duplicate", {}).status_code, 400)
        self.assert_master_is_flatten()

    def test_stale_hashes_conflict(self) -> None:
        lid, ink = self.layered_hero()
        h, w = ink.shape[:2]
        stale = "0" * 64
        n = self.history_len()
        before = self.master_sha()
        for r in (self.post("/api/assets/hero/layers", {"expected_sha256": stale}),
                  self.patch(f"/api/assets/hero/layers/{lid}", {"name": "x", "expected_sha256": stale}),
                  self.delete(f"/api/assets/hero/layers/{lid}", {"expected_sha256": stale}),
                  self.post("/api/assets/hero/layers/reorder", {"order": [lid, "base"], "expected_sha256": stale}),
                  self.post(f"/api/assets/hero/layers/{lid}/duplicate", {"expected_sha256": stale}),
                  self.post(f"/api/assets/hero/layers/{lid}/merge-down", {"expected_sha256": stale}),
                  self.post("/api/assets/hero/layers/flatten", {"expected_sha256": stale}),
                  self.post("/api/assets/hero/wrap-shift", {"dx": 1, "expected_sha256": stale}),
                  self.put(f"/api/assets/hero/pixels/layer:{lid}",
                           {"width": w, "height": h, "rgba_b64": _b64(ink), "expected_sha256": stale}),
                  self.put(f"/api/assets/hero/pixels/layer:{lid}",
                           {"width": w, "height": h, "rgba_b64": _b64(ink), "expected_sha256": before,
                            "expected_layer_sha256": stale})):
            self.assertEqual(r.status_code, 409, r.text)
            self.assertTrue(r.json()["error"]["conflict"])
        self.assertEqual(self.master_sha(), before)
        self.assertEqual(self.history_len(), n)

    def test_layer_ops_broadcast_file_changed(self) -> None:
        self.create()
        with self.client.websocket_connect(f"/ws?token={ts.TOKEN}") as ws:
            self.assertEqual(ws.receive_json()["type"], "hello")
            res = self.ok(self.post("/api/assets/hero/layers", {}))
            msg, _ = ts._ws_until(ws, lambda m: m.get("type") == "file_changed" and m.get("op") == "layer_add")
            self.assertEqual(msg["asset"], "hero")
            self.assertTrue(msg["layers_changed"])
            self.assertEqual(msg["sha256"], res["sha256"])
            self.assertIn("assets/hero/master.png", msg["paths"])
            self.ok(self.post("/api/assets/hero/wrap-shift", {"dx": 1}))
            msg, _ = ts._ws_until(ws, lambda m: m.get("type") == "file_changed" and m.get("op") == "wrap_shift")
            self.assertIn("assets/hero/master.png", msg["paths"])


# ---------------------------------------------------------------------------
# Wrap-shift
# ---------------------------------------------------------------------------

class TestWrapShift(_V08Case):
    def test_wrap_shift_is_one_undoable_entry(self) -> None:
        self.create()
        mpath, ppath = self.root / "assets/hero/master.png", self.root / "assets/hero/pins.png"
        master = _png_arr(mpath)
        h, w = master.shape[:2]
        pins = np.zeros((h, w, 4), dtype=np.uint8)
        pins[2:5, 1:3] = 255
        self.ok(self.put("/api/assets/hero/pixels/pins", {"width": w, "height": h, "rgba_b64": _b64(pins)}))
        m_bytes, p_bytes = mpath.read_bytes(), ppath.read_bytes()
        n = self.history_len()
        res = self.ok(self.post("/api/assets/hero/wrap-shift", {"dx": 3, "dy": -2, "expected_sha256": self.master_sha()}))
        for key in ("noop", "sha256", "master_sha256", "pins_sha256", "layers", "shifted", "entry_id",
                    "can_undo", "can_redo", "stale", "lint"):
            self.assertIn(key, res)
        self.assertFalse(res["noop"])
        self.assertIsNone(res["layers"])
        self.assertEqual(res["sha256"], self.master_sha())
        self.assertEqual(res["master_sha256"], res["sha256"])
        self.assertEqual(res["pins_sha256"], sha256_file(ppath))
        self.assertIn("master.png", res["shifted"])
        self.assertIn("pins.png", res["shifted"])
        self.assertEqual(self.history_len(), n + 1)
        np.testing.assert_array_equal(_png_arr(mpath), np.roll(master, (-2, 3), axis=(0, 1)))
        np.testing.assert_array_equal(_png_arr(ppath)[..., 3], np.roll(pins, (-2, 3), axis=(0, 1))[..., 3])
        # ONE undo restores master and pins byte-identically
        self.ok(self.post("/api/assets/hero/undo", {}))
        self.assertEqual(mpath.read_bytes(), m_bytes)
        self.assertEqual(ppath.read_bytes(), p_bytes)

    def test_wrap_shift_layered_and_noop(self) -> None:
        lid, ink = self.layered_hero()
        h, w = ink.shape[:2]
        base_before = _png_arr(self.root / "assets/hero/layers/base.png")
        res = self.ok(self.post("/api/assets/hero/wrap-shift", {"dx": -1, "dy": 4}))
        self.assertEqual([l["id"] for l in res["layers"]], ["base", lid])
        self.assertIn(f"layers/{lid}.png", res["shifted"])
        np.testing.assert_array_equal(_pix(self.get(f"/api/assets/hero/pixels/layer:{lid}").json()),
                                      np.roll(ink, (4, -1), axis=(0, 1)))
        np.testing.assert_array_equal(_png_arr(self.root / "assets/hero/layers/base.png"),
                                      np.roll(base_before, (4, -1), axis=(0, 1)))
        self.assert_master_is_flatten()
        # zero (or full-period) shift: noop, no journal entry
        n, sha = self.history_len(), self.master_sha()
        for body in ({"dx": 0, "dy": 0}, {"dx": w, "dy": -h}, {}):
            res = self.ok(self.post("/api/assets/hero/wrap-shift", body))
            self.assertTrue(res["noop"])
            self.assertIsNone(res["entry_id"])
            self.assertEqual(res["sha256"], sha)
            self.assertEqual(res["shifted"], [])
            self.assertEqual(len(res["layers"]), 2)
        self.assertEqual(self.history_len(), n)
        for bad in ({"dx": "1"}, {"dx": 1.5}, {"dy": True}):
            self.assertEqual(self.post("/api/assets/hero/wrap-shift", bad).status_code, 400)


# ---------------------------------------------------------------------------
# on_layers 409
# ---------------------------------------------------------------------------

class TestOnLayers(_V08Case):
    def _assert_layered_409(self, r) -> None:
        self.assertEqual(r.status_code, 409, r.text)
        res = r.json()
        self.assertFalse(res["ok"])
        self.assertTrue(res["error"]["layered"])
        self.assertEqual(res["error"]["layer_count"], 2)
        self.assertIn("error", res)

    def test_outline_lint_fix_and_put_master_refuse_then_flatten(self) -> None:
        # outline
        self.layered_hero()
        n, sha = self.history_len(), self.master_sha()
        self._assert_layered_409(self.post("/api/assets/hero/outline", {}))
        self.assertEqual((self.history_len(), self.master_sha()), (n, sha))
        self.assertEqual(self.post("/api/assets/hero/outline", {"on_layers": "merge"}).status_code, 400)
        res = self.ok(self.post("/api/assets/hero/outline", {"on_layers": "flatten"}))
        self.assertEqual(res["layers_dropped"], 2)
        self.assertIsNone(self.project.get_layers("hero"))
        self.ok(self.post("/api/assets/hero/undo", {}))  # one undo restores the stack
        self.assertEqual(len(self.project.get_layers("hero")), 2)
        self.assert_master_is_flatten()

        # lint-fix (layer-1 holds an off-palette red patch, so there is something to fix)
        n, sha = self.history_len(), self.master_sha()
        self._assert_layered_409(self.post("/api/assets/hero/lint", {"fix": True}))
        self._assert_layered_409(self.post("/api/assets/hero/lint-fix", {}))
        self.assertEqual((self.history_len(), self.master_sha()), (n, sha))
        res = self.ok(self.post("/api/assets/hero/lint-fix", {"on_layers": "flatten"}))
        self.assertTrue(res["changed"])
        self.assertEqual(res["layers_dropped"], 2)
        self.assertIsNone(self.project.get_layers("hero"))
        self.ok(self.post("/api/assets/hero/undo", {}))

        # PUT pixels/master
        arr = _png_arr(self.root / "assets/hero/master.png")
        n, sha = self.history_len(), self.master_sha()
        self._assert_layered_409(self.put_master(arr))
        self.assertEqual((self.history_len(), self.master_sha()), (n, sha))
        res = self.ok(self.put_master(arr, on_layers="flatten"))
        self.assertEqual(res["layers_dropped"], 2)
        self.assertIsNone(self.ok(self.get("/api/assets/hero/layers"))["layers"])
        self.assert_master_is_flatten()


class TestAcceptOnLayers(_V08Case):
    with_comfy = True

    def test_accept_candidate_on_layered_asset(self) -> None:
        self.layered_hero()
        job = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "a knight", "n": 1, "seed": 3}).json()
        done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        sha = self.master_sha()
        r = self.post(f"/api/jobs/{job['job_id']}/accept", {"index": 1})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertTrue(r.json()["error"]["layered"])
        self.assertEqual(r.json()["error"]["layer_count"], 2)
        self.assertEqual(self.master_sha(), sha)
        res = self.ok(self.post(f"/api/jobs/{job['job_id']}/accept",
                                {"index": 1, "on_layers": "flatten", "expected_sha256": sha}))
        self.assertEqual(res["sha256"], self.master_sha())
        self.assertIsNone(self.project.get_layers("hero"))


# ---------------------------------------------------------------------------
# Palette swap on layers
# ---------------------------------------------------------------------------

class TestPaletteSwapLayers(_V08Case):
    def test_palette_swap_remaps_every_layer(self) -> None:
        lid, ink = self.layered_hero()
        before = {l["id"]: _png_arr(self.root / "assets/hero/layers" / l["file"]) for l in self.project.get_layers("hero")}
        n = self.history_len()
        res = self.ok(self.post("/api/assets/hero/palette-swap", {"palette": "nes_bone_knight", "metric": "oklab"}))
        self.assertEqual(self.history_len(), n + 1)
        self.assertEqual([l["id"] for l in res["layers"]], ["base", lid])
        self.assertEqual(res["sha256"], self.master_sha())
        allowed = {tuple(int(v) for v in c) for c in load_palette(BONE)} | {(0, 0, 0)}
        for layer in self.project.get_layers("hero"):
            arr = _png_arr(self.root / "assets/hero/layers" / layer["file"])
            np.testing.assert_array_equal(arr[..., 3], before[layer["id"]][..., 3])
            used = {tuple(int(v) for v in c) for c in arr[arr[..., 3] >= 128][:, :3]}
            self.assertTrue(used, layer["id"])
            self.assertLessEqual(used, allowed, layer["id"])
            self.assertFalse(np.array_equal(arr, before[layer["id"]]), layer["id"])
        self.assertEqual(self.project.get_asset("hero")["palette"], "nes_bone_knight")
        self.assert_master_is_flatten()
        self.ok(self.post("/api/assets/hero/undo", {}))
        np.testing.assert_array_equal(_png_arr(self.root / f"assets/hero/layers/{lid}.png"), before[lid])


# ---------------------------------------------------------------------------
# Quality lint
# ---------------------------------------------------------------------------

class TestQualityLint(_V08Case):
    def test_quality_block_detects_orphan(self) -> None:
        self.create(archetype=None, size=[16, 16])
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[4:11, 4:11] = (200, 40, 40, 255)
        self.ok(self.put_master(arr))
        clean = self.ok(self.get("/api/assets/hero/lint?quality=1"))["quality"]
        self.assertEqual(clean["metrics"]["orphan_pixels"], 0)
        self.assertNotIn("quality", self.ok(self.get("/api/assets/hero/lint")))
        self.assertNotIn("quality", self.ok(self.post("/api/assets/hero/lint", {})))
        arr[7, 7] = (40, 200, 40, 255)  # orphan: no same-color neighbour
        self.ok(self.put_master(arr))
        for res in (self.ok(self.get("/api/assets/hero/lint?quality=true")),
                    self.ok(self.post("/api/assets/hero/lint", {"quality": True}))):
            q = res["quality"]
            self.assertGreaterEqual(q["metrics"]["orphan_pixels"], 1)
            issue = next(i for i in q["issues"] if i["rule"] == "orphan_pixels")
            self.assertIn([7, 7], [list(p) for p in issue["pixels"]])
            self.assertIn("pass", res)  # the regular lint report is still there
        self.assertEqual(self.history_len(), 3)  # create + 2 edits: lint / quality never write


# ---------------------------------------------------------------------------
# Export: emission presets + layered aseprite
# ---------------------------------------------------------------------------

class TestExportV08(_V08Case):
    def test_emissive_presets(self) -> None:
        self.create()
        neon = self.ok(self.post("/api/assets/hero/export", {"formats": ["emission"], "emissive": "neon"}))
        self.assertIn("emission_atlas", neon["paths"])
        none = self.ok(self.post("/api/assets/hero/export", {"formats": ["emission"], "emissive": "none"}))
        self.assertEqual(none["maps"]["emissive_pixels"], 0)
        mixed = self.ok(self.post("/api/assets/hero/export", {
            "formats": ["emission"], "emissive": "neon,#ffcc00", "emissive_min_chroma": 0.2,
            "emissive_min_lightness": 0.5, "emissive_exclude": ["#ffffff"]}))
        self.assertIn("emission_atlas", mixed["paths"])
        for bad in ({"emissive": "bogus"}, {"emissive": 3}, {"emissive": "none,neon"},
                    {"emissive_min_lightness": 2}, {"emissive_min_chroma": "x"}, {"emissive_exclude": 5}):
            r = self.post("/api/assets/hero/export", {"formats": ["emission"], **bad})
            self.assertEqual(r.status_code, 400, (bad, r.text))

    def test_layered_aseprite_export(self) -> None:
        self.create()
        flat = self.ok(self.post("/api/assets/hero/export", {"formats": ["aseprite"]}))
        self.assertNotIn("aseprite_layers", flat["paths"])
        lid, _ink = self.layered_hero(create=False)
        self.ok(self.patch(f"/api/assets/hero/layers/{lid}", {"name": "Ink", "opacity": 160}))
        res = self.ok(self.post("/api/assets/hero/export", {"formats": ["aseprite"]}))
        self.assertEqual(res["paths"]["aseprite_layers"], "exports/hero/hero_layers.aseprite")
        self.assertIn("aseprite", res["paths"])
        path = self.root / res["paths"]["aseprite_layers"]
        doc = read_aseprite(str(path))
        names = [l["name"] if isinstance(l, dict) else l for l in doc["layers"]]
        self.assertEqual(names, ["Base", "Ink"])
        dl = self.get(res["urls"]["aseprite_layers"])
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.content, path.read_bytes())
        self.assertEqual(self.get("/api/exports/hero/hero_layers.aseprite").status_code, 200)


if __name__ == "__main__":
    unittest.main()
