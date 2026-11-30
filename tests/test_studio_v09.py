"""Offline tests for the v0.9 Studio backend: engine-format exports (pixi, phaser, love2d, css,
indexed, unity) with ``palette`` / ``pixels_per_unit`` options, safe download headers for exported
text/HTML files, UI-kit asset creation and the new ``/api/info`` keys (mode8.studio.app)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

try:  # shared Studio test harness
    from tests import test_studio as ts
except ImportError:  # pragma: no cover - run from inside tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_studio as ts  # type: ignore[no-redef]

from mode8.engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS  # noqa: E402
from mode8.pixelize import load_palette, resolve_palette  # noqa: E402
from mode8.ui import DEFAULT_SIZES, KIND_STATES, UI_KINDS, UI_STYLES  # noqa: E402

H = ts.H

# files[<key>] each engine adds (besides the shared atlas_png / atlas_json).
ENGINE_FILE_KEYS = {
    "pixi": {"pixi_spritesheet_json": "hero_pixi.json"},
    "phaser": {"phaser_anims_json": "hero_phaser_anims.json", "phaser_atlas_json": "hero_phaser_atlas.json"},
    # BC-T5e: LOVE also writes its runtime helper; Unity writes a clip (+ .meta) per animation and a controller
    # (+ .meta). Files without a report key of their own (the clips and the .meta files) are `<fmt>_file<i>`,
    # i = their index in the engine report's `files`.
    "love2d": {"love2d_module_lua": "hero.lua", "love2d_runtime_lua": "mode8_sprite.lua"},
    "css": {"css_stylesheet": "hero.css", "css_demo_html": "hero_demo.html"},
    "indexed": {"indexed_png": "hero_indexed.png", "indexed_hex": "hero.hex"},
    "unity": {"unity_meta": "hero_atlas.png.meta", "unity_file1": "hero_master.anim",
              "unity_file2": "hero_master.anim.meta", "unity_controller": "hero.controller",
              "unity_file4": "hero.controller.meta"},
}
# Unity clips and controllers are YAML text like the .meta files: served as plain-text attachments.
ATTACHMENT_SUFFIXES = (".lua", ".css", ".html", ".meta", ".hex", ".anim", ".controller")


class _V09Case(ts._StudioCase):
    with_comfy = False

    def ok(self, r, status: int = 200) -> dict:
        self.assertEqual(r.status_code, status, r.text)
        res = r.json()
        self.assertTrue(res.get("ok", True), res)
        return res

    def export(self, body: dict, name: str = "hero"):
        return self.post(f"/api/assets/{name}/export", body)

    def history_len(self, name: str = "hero") -> int:
        return len(self.get(f"/api/assets/{name}/history?limit=500").json()["entries"])


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class TestV09Auth(_V09Case):
    def test_new_and_changed_routes_require_token(self) -> None:
        self.create()
        self.ok(self.export({"formats": ["css"]}))
        routes = [
            ("GET", "/api/info", None),
            ("POST", "/api/assets", {"name": "btn", "ui_kind": "button", "style": "flat"}),
            ("POST", "/api/assets/hero/export", {"formats": ["pixi", "unity"], "pixels_per_unit": 8}),
            ("GET", "/api/exports/hero/hero_demo.html", None),
            ("GET", "/api/exports/hero/hero.css", None),
        ]
        for method, path, body in routes:
            for headers in ({}, {"X-Mode8-Token": "wrong"}):
                r = self.client.request(method, path, headers=headers, json=body)
                self.assertEqual(r.status_code, 401, (method, path, headers))
                self.assertFalse(r.json()["ok"])
            r = self.client.request(method, path, headers={**H, "Host": "evil.example"}, json=body)
            self.assertEqual(r.status_code, 403, (method, path))
        self.assertFalse((self.root / "assets" / "btn").exists())
        self.assertFalse((self.root / "exports" / "hero" / "hero_pixi.json").exists())
        # the token cookie / query parameter still work for downloads (as <a href> links use them)
        r = self.client.get(f"/api/exports/hero/hero.css?token={ts.TOKEN}")
        self.assertEqual(r.status_code, 200, r.text)


# ---------------------------------------------------------------------------
# Engine exports
# ---------------------------------------------------------------------------

class TestEngineExports(_V09Case):
    def assert_download(self, url: str, filename: str) -> bytes:
        r = self.get(url)
        self.assertEqual(r.status_code, 200, (url, r.text))
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff", url)
        self.assertEqual(r.headers.get("cache-control"), "no-store", url)
        if filename.endswith(ATTACHMENT_SUFFIXES):
            self.assertEqual(r.headers["content-type"], "text/plain; charset=utf-8", url)
            self.assertEqual(r.headers.get("content-disposition"), f'attachment; filename="{filename}"', url)
            self.assertIn("sandbox", r.headers.get("content-security-policy", ""), url)
        elif filename.endswith(".png"):
            self.assertEqual(r.headers["content-type"], "image/png", url)
            self.assertNotIn("content-disposition", r.headers)
        elif filename.endswith(".json"):
            self.assertEqual(r.headers["content-type"], "application/json", url)
            self.assertNotIn("content-disposition", r.headers)
        return r.content

    def test_each_engine_format_exports_and_downloads(self) -> None:
        self.create()
        for fmt in ENGINE_FORMATS:
            with self.subTest(fmt=fmt):
                res = self.ok(self.export({"formats": [fmt]}))
                self.assertEqual(res["formats"], [fmt])
                self.assertEqual(res["paths"]["atlas_png"], "exports/hero/hero_atlas.png")
                self.assertEqual(res["paths"]["atlas_json"], "exports/hero/hero_atlas.json")
                eng = res[fmt]  # the export_sprites engine report, project-relative paths
                self.assertEqual(eng["stability"], "experimental" if fmt in EXPERIMENTAL_ENGINE_FORMATS else "stable")
                self.assertEqual(sorted(k for k in res["paths"] if k.startswith(fmt + "_")),
                                 sorted(ENGINE_FILE_KEYS[fmt]))
                for key, filename in {**ENGINE_FILE_KEYS[fmt], "atlas_png": "hero_atlas.png",
                                      "atlas_json": "hero_atlas.json"}.items():
                    self.assertEqual(res["paths"][key], f"exports/hero/{filename}")
                    self.assertTrue((self.root / res["paths"][key]).is_file())
                    self.assertEqual(res["urls"][key], f"/api/exports/hero/{filename}")
                    data = self.assert_download(res["urls"][key], filename)
                    self.assertEqual(data, (self.root / res["paths"][key]).read_bytes())
                for v in eng.values():  # summaries never leak absolute paths
                    self.assertFalse(isinstance(v, str) and v.startswith("/"), eng)

    def test_all_engines_with_defaults_and_godot(self) -> None:
        self.create()
        res = self.ok(self.export({"formats": ["godot", *ENGINE_FORMATS, "aseprite"]}))
        self.assertEqual(sorted(f for f in ENGINE_FORMATS if f in res), sorted(ENGINE_FORMATS))
        for keys in ENGINE_FILE_KEYS.values():
            for key in keys:
                self.assertIn(key, res["paths"])
        self.assertIn("godot_tres", res["paths"])
        self.assertIn("aseprite", res["paths"])
        # the default export (no formats) is unchanged and has no engine report
        res = self.ok(self.export({}))
        self.assertFalse(set(ENGINE_FORMATS) & set(res))
        self.assertIn("gif", res["paths"])

    def test_html_demo_is_inert_attachment(self) -> None:
        self.create()
        res = self.ok(self.export({"formats": ["css"]}))
        r = self.get(res["urls"]["css_demo_html"])
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("text/plain"))
        self.assertNotIn("html", r.headers["content-type"])
        self.assertTrue(r.headers["content-disposition"].startswith("attachment"))
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertIn(b"<html", r.content.lower())

    def test_pixels_per_unit(self) -> None:
        self.create()
        res = self.ok(self.export({"formats": ["unity"], "pixels_per_unit": 32}))
        self.assertEqual(res["unity"]["pixels_per_unit"], 32)
        self.assertEqual(res["unity"]["stability"], "experimental")
        self.assertNotIn("experimental", res["unity"])
        meta = (self.root / res["paths"]["unity_meta"]).read_text(encoding="utf-8")
        self.assertIn("spritePixelsToUnits: 32", meta)
        res = self.ok(self.export({"formats": ["unity"], "pixels_per_unit": "8"}))
        self.assertEqual(res["unity"]["pixels_per_unit"], 8)
        res = self.ok(self.export({"formats": ["unity"]}))
        self.assertEqual(res["unity"]["pixels_per_unit"], 16)

    def test_palette_option(self) -> None:
        self.create()  # the knight draft uses the project default palette (nes_crimson_hero)
        res = self.ok(self.export({"formats": ["indexed"], "palette": "nes_crimson_hero"}))
        hexes = (self.root / res["paths"]["indexed_hex"]).read_text(encoding="utf-8").split()
        pal = ["{:02x}{:02x}{:02x}".format(*c) for c in load_palette(resolve_palette("nes_crimson_hero"))]
        self.assertTrue(set(pal) <= set(hexes), (pal, hexes))
        with Image.open(self.root / res["paths"]["indexed_png"]) as im:
            self.assertEqual(im.mode, "P")
        # ".gpl" suffix is tolerated; a project palette (palettes/<name>.gpl) is found first
        self.ok(self.export({"formats": ["indexed"], "palette": "nes_crimson_hero.gpl"}))
        colors = [tuple(int(v) for v in c) for c in load_palette(resolve_palette("nes_crimson_hero"))]
        self.ok(self.put("/api/palettes/mine", {"colors": ["#%02x%02x%02x" % c for c in colors]}))
        res = self.ok(self.export({"formats": ["indexed"], "palette": "mine"}))
        self.assertTrue((self.root / res["paths"]["indexed_hex"]).is_file())
        # a palette the art does not fit is a clean 400 (indexed refuses off-palette colors)
        r = self.export({"formats": ["indexed"], "palette": "monochrome_1bit"})
        self.assertEqual(r.status_code, 400, r.text)

    def test_bad_format_palette_ppu_are_400(self) -> None:
        self.create()
        before = sorted(p.name for p in (self.root / "exports").rglob("*")) if (self.root / "exports").exists() else []
        bad = [
            {"formats": ["godot4"]},
            {"formats": ["pixi", "bogus"]},
            {"formats": "pixi,bogus"},  # a comma string is accepted since 1.0.1 (like --formats); its items are checked
            {"formats": [3]},
            {"formats": ["indexed"], "palette": "no_such_palette"},
            {"formats": ["indexed"], "palette": 5},
            {"formats": ["indexed"], "palette": ["#ffffff"]},
            {"formats": ["indexed"], "palette": "../../etc/passwd"},
            {"formats": ["indexed"], "palette": "/etc/passwd"},
            {"formats": ["indexed"], "palette": "..\\secret"},
            {"formats": ["indexed"], "palette": "palettes/nes_crimson_hero"},
            {"formats": ["indexed"], "palette": ".hidden"},
            {"formats": ["unity"], "pixels_per_unit": 0},
            {"formats": ["unity"], "pixels_per_unit": -4},
            {"formats": ["unity"], "pixels_per_unit": 100000},
            {"formats": ["unity"], "pixels_per_unit": 1.5},
            {"formats": ["unity"], "pixels_per_unit": True},
            {"formats": ["unity"], "pixels_per_unit": "abc"},
            {"formats": ["unity"], "pixels_per_unit": [16]},
            {"formats": ["pixi"], "pixels_per_unit": "-1"},
        ]
        for body in bad:
            r = self.export(body)
            self.assertEqual(r.status_code, 400, (body, r.text))
            self.assertFalse(r.json()["ok"])
        after = sorted(p.name for p in (self.root / "exports").rglob("*")) if (self.root / "exports").exists() else []
        self.assertEqual(after, before)  # validated before anything is written

    def test_symlinked_project_palette_refused(self) -> None:
        self.create()
        outside = Path(self._tmp.name) / "outside.gpl"
        outside.write_bytes(Path(resolve_palette("nes_crimson_hero")).read_bytes())
        (self.root / "palettes").mkdir(exist_ok=True)
        (self.root / "palettes" / "evil.gpl").symlink_to(outside)
        r = self.export({"formats": ["indexed"], "palette": "evil"})
        self.assertEqual(r.status_code, 400, r.text)

    def test_download_traversal_and_unknown_files_rejected(self) -> None:
        self.create()
        self.ok(self.export({"formats": ["css", "love2d"]}))
        outside = self.root / "assets" / "hero" / "secret.lua"
        outside.write_text("return 1\n", encoding="utf-8")
        for path in (
            "/api/exports/hero/..%2Fsecret.lua",
            "/api/exports/hero/..%2F..%2Fassets%2Fhero%2Fsecret.lua",
            "/api/exports/hero/%2E%2E%2Fhero.css",
            "/api/exports/hero/hero..css",
            "/api/exports/hero/.hero.css",
            "/api/exports/hero/hero.css.exe",
            "/api/exports/hero/hero.htm",
            "/api/exports/hero/hero.svg",
            "/api/exports/hero/hero.js",
            "/api/exports/..%2Fassets/secret.lua",
            "/api/exports/hero/missing.lua",
            "/api/exports/hero/..",
        ):
            r = self.get(path)
            self.assertIn(r.status_code, (400, 404), (path, r.status_code, r.text))
            self.assertNotEqual(r.content, b"return 1\n", path)
        # a symlink inside exports/ pointing outside is never served
        (self.root / "exports" / "hero" / "link.lua").symlink_to(outside)
        r = self.get("/api/exports/hero/link.lua")
        self.assertIn(r.status_code, (400, 404), r.text)


# ---------------------------------------------------------------------------
# UI-kit assets
# ---------------------------------------------------------------------------

class TestUiAssets(_V09Case):
    def test_every_kind_and_style(self) -> None:
        palette = {tuple(int(v) for v in c) for c in load_palette(resolve_palette("nes_crimson_hero"))}
        palette.add((0, 0, 0))
        for kind in UI_KINDS:
            for style in UI_STYLES:
                name = f"{kind}_{style}"
                with self.subTest(kind=kind, style=style):
                    r = self.post("/api/assets", {"name": name, "ui_kind": kind, "style": style})
                    self.assertEqual(r.status_code, 201, r.text)
                    det = r.json()
                    self.assertEqual(det["name"] if "name" in det else name, name)
                    sidecar = self.project._read_sidecar(name)
                    self.assertEqual(sidecar["ui"]["kind"], kind)
                    self.assertEqual(sidecar["ui"]["style"], style)
                    self.assertIn("margins", sidecar["ui"])
                    self.assertEqual(sidecar["size"], list(DEFAULT_SIZES[kind]))
                    with Image.open(self.root / "assets" / name / "master.png") as im:
                        arr = np.array(im.convert("RGBA"))
                    self.assertEqual(arr.shape[1::-1], DEFAULT_SIZES[kind])
                    opaque = {tuple(int(v) for v in px[:3]) for px in arr.reshape(-1, 4) if px[3]}
                    self.assertTrue(opaque, name)
                    self.assertTrue(opaque <= palette, (name, opaque - palette))  # project palette used
                    hist = self.get(f"/api/assets/{name}/history").json()["entries"]
                    self.assertEqual(len(hist), 1)
                    self.assertEqual(hist[0]["op"], "create_asset")
                    self.assertEqual(hist[0]["actor"], "human")

    def test_defaults_states_size_palette_actor(self) -> None:
        r = self.post("/api/assets", {"name": "b1", "ui_kind": "button"})
        self.assertEqual(r.status_code, 201, r.text)
        ui = self.project._read_sidecar("b1")["ui"]
        self.assertEqual((ui["style"], ui["state"]), ("bevel", KIND_STATES["button"][0]))
        r = self.post("/api/assets", {"name": "b2", "ui_kind": "button", "style": "scifi", "state": "pressed",
                                      "size": [40, 20], "palette": "gameboy_dmg", "actor": "agent"})
        self.assertEqual(r.status_code, 201, r.text)
        side = self.project._read_sidecar("b2")
        self.assertEqual(side["ui"]["state"], "pressed")
        self.assertEqual(side["size"], [40, 20])
        self.assertEqual(side["palette"], "gameboy_dmg")
        gb = {tuple(int(v) for v in c) for c in load_palette(resolve_palette("gameboy_dmg"))} | {(0, 0, 0)}
        with Image.open(self.root / "assets" / "b2" / "master.png") as im:
            arr = np.array(im.convert("RGBA"))
        opaque = {tuple(int(v) for v in px[:3]) for px in arr.reshape(-1, 4) if px[3]}
        self.assertTrue(opaque <= gb, opaque - gb)
        self.assertEqual(self.get("/api/assets/b2/history").json()["entries"][0]["actor"], "agent")
        r = self.post("/api/assets", {"name": "hb", "ui_kind": "health_bar", "state": "fill"})
        self.assertEqual(r.status_code, 201, r.text)
        # a UI asset exports like any other asset
        res = self.ok(self.export({"formats": ["atlas", "css"]}, name="hb"))
        self.assertIn("css_stylesheet", res["paths"])

    def test_bad_ui_requests_are_400(self) -> None:
        bad = [
            {"ui_kind": "window"},
            {"ui_kind": 3},
            {"ui_kind": ["button"]},
            {"ui_kind": "button", "style": "glossy"},
            {"ui_kind": "button", "style": 1},
            {"ui_kind": "button", "state": "exploded"},
            {"ui_kind": "panel", "state": "hover"},
            {"ui_kind": "button", "state": 2},
            {"ui_kind": "dialog_box", "size": [3, 3]},
            {"ui_kind": "panel", "size": [0, 10]},
            {"ui_kind": "panel", "archetype": "knight_right"},
            {"ui_kind": "panel", "palette": "../../etc/passwd"},
        ]
        for i, extra in enumerate(bad):
            r = self.post("/api/assets", {"name": f"bad{i}", **extra})
            self.assertEqual(r.status_code, 400, (extra, r.text))
            self.assertFalse(r.json()["ok"])
            self.assertFalse((self.root / "assets" / f"bad{i}" / "master.png").exists(), extra)
        # duplicate names still conflict
        self.assertEqual(self.post("/api/assets", {"name": "p", "ui_kind": "panel"}).status_code, 201)
        self.assertEqual(self.post("/api/assets", {"name": "p", "ui_kind": "panel"}).status_code, 409)

    def test_plain_create_unaffected(self) -> None:
        self.create()  # archetype path
        r = self.post("/api/assets", {"name": "blank", "size": [16, 16]})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertNotIn("ui", self.project._read_sidecar("blank"))
        self.assertNotIn("ui", self.project._read_sidecar("hero"))


# ---------------------------------------------------------------------------
# /api/info
# ---------------------------------------------------------------------------

class TestInfoV09(_V09Case):
    def test_info_keys(self) -> None:
        info = self.ok(self.get("/api/info"))
        self.assertEqual(info["ui_kinds"], list(UI_KINDS))
        self.assertEqual(info["ui_styles"], list(UI_STYLES))
        self.assertEqual(info["ui_states"], {k: list(v) for k, v in KIND_STATES.items()})
        self.assertEqual(info["ui_default_sizes"], {k: list(v) for k, v in DEFAULT_SIZES.items()})
        self.assertEqual([e["id"] for e in info["engine_formats"]], list(ENGINE_FORMATS))
        for e in info["engine_formats"]:
            self.assertEqual(set(e), {"id", "stability"})
            self.assertEqual(e["stability"], "experimental" if e["id"] in EXPERIMENTAL_ENGINE_FORMATS else "stable")
        self.assertEqual(dict((e["id"], e["stability"]) for e in info["engine_formats"])["unity"], "experimental")
        # existing keys are unchanged
        for key in ("mode8_version", "config", "project_root", "comfy_url", "source_url", "license", "archetypes",
                    "rigs", "tile_kinds", "export_formats", "metrics", "dithers", "art_types", "token_required"):
            self.assertIn(key, info)
        for fmt in ENGINE_FORMATS:
            self.assertIn(fmt, info["export_formats"])
        self.assertIn("aseprite", info["export_formats"])


class TestReviewFixesV09(_V09Case):
    """Regressions for the v0.9 Studio review findings."""

    def test_indexed_defaults_to_the_asset_palette(self) -> None:
        # The asset is drawn in vibrant_16 while the project default is nes_crimson_hero: with no `palette`
        # in the body the indexed export must use the asset's palette (its full table, in palette order).
        self.create(palette="vibrant_16")
        res = self.ok(self.export({"formats": ["indexed"]}))
        hexes = (self.root / res["paths"]["indexed_hex"]).read_text(encoding="utf-8").split()
        pal = ["{:02x}{:02x}{:02x}".format(*(int(v) for v in c)) for c in load_palette(resolve_palette("vibrant_16"))]
        # palette order exactly, plus the outline black the draft uses (appended by the indexed engine)
        self.assertEqual(hexes, pal + ["000000"])
        # the same table as naming the palette explicitly
        res = self.ok(self.export({"formats": ["indexed"], "palette": "vibrant_16"}))
        self.assertEqual((self.root / res["paths"]["indexed_hex"]).read_text(encoding="utf-8").split(), hexes)

    def test_pixels_per_unit_uses_the_engine_limit_and_rule(self) -> None:
        from mode8.engines.unity import MAX_PIXELS_PER_UNIT
        from mode8.studio import app as studio_app

        self.assertIs(studio_app.MAX_PIXELS_PER_UNIT, MAX_PIXELS_PER_UNIT)
        self.create()
        for value, want in ((32.0, 32), (MAX_PIXELS_PER_UNIT, MAX_PIXELS_PER_UNIT), (" 12 ", 12)):
            with self.subTest(ppu=value):
                res = self.ok(self.export({"formats": ["unity"], "pixels_per_unit": value}))
                self.assertEqual(res["unity"]["pixels_per_unit"], want)
        for value in (MAX_PIXELS_PER_UNIT + 1, 4097.0, 99999999999, 2.5, False):
            with self.subTest(ppu=value):
                r = self.export({"formats": ["unity"], "pixels_per_unit": value})
                self.assertEqual(r.status_code, 400, r.text)
                self.assertIn("pixels_per_unit", r.json()["error"]["msg"] if isinstance(r.json().get("error"), dict)
                              else r.text)

    def test_unity_guids_use_the_cli_default_unless_namespaced(self) -> None:
        from mode8.engines.unity import guid_for

        self.create()
        res = self.ok(self.export({"formats": ["unity"]}))
        guid = res["unity"]["guid"]
        self.assertEqual(guid, guid_for("hero", "hero_atlas.png"))  # same default as the CLI / MCP: none
        res = self.ok(self.export({"formats": ["unity"], "guid_namespace": "studio-test"}))
        self.assertEqual(res["unity"]["guid"],
                         guid_for("hero", "hero_atlas.png", namespace="studio-test"))

    def test_ui_kind_with_art_type_is_400(self) -> None:
        r = self.post("/api/assets", {"name": "uix", "ui_kind": "panel", "art_type": "tile"})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("art_type", r.text)
        self.assertFalse((self.root / "assets" / "uix").exists())
        # each on its own is fine
        self.assertEqual(self.post("/api/assets", {"name": "p", "ui_kind": "panel", "art_type": ""}).status_code, 201)

    def test_ui_kind_size_is_capped_at_1024(self) -> None:
        r = self.post("/api/assets", {"name": "big", "ui_kind": "panel", "size": [1025, 16]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("1..1024", r.text)
        self.assertFalse((self.root / "assets" / "big").exists())


if __name__ == "__main__":
    unittest.main()
