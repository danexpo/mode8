"""Tests for the web engine writers: `mode8.engines.pixi`, `mode8.engines.phaser`, `mode8.engines.css`.

Everything goes through `export_sprites(..., formats=["pixi", "phaser", "css"])`, so the writers are
checked against the real packed atlas. The CSS output is additionally rendered in headless Chromium
(served from a local `http.server` on an ephemeral 127.0.0.1 port): every static frame of the demo
page, and every animation frame, must match its source PNG pixel for pixel.
"""
from __future__ import annotations

import dataclasses
import functools
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from browser_harness import BrowserSession, skip_without_browser  # noqa: E402
from mode8.boxes import pivot_from_master, pivot_reference  # noqa: E402
from mode8.engines import ExportContext, css, phaser, pixi  # noqa: E402
from mode8.export import _natural_key, export_sprites, pack_atlas  # noqa: E402

WEB_FORMATS = ["pixi", "phaser", "css"]
# Frame name -> size. `attack` is wider than the rest and `Hurt 1` needs slugging / escaping.
FRAME_SIZES = {"idle": (16, 20), "walk_0": (16, 20), "walk_1": (16, 20), "walk_2": (16, 20),
               "attack": (24, 20), "Hurt 1": (16, 20)}
ANIMS = {
    "idle": {"frames": ["idle"], "fps": 4},
    "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_1"], "fps": 12},
    "attack": {"frames": ["attack", "Hurt 1"], "fps": 10, "loop": False},
}
CLASS_RE = re.compile(r"^m8-[a-z0-9_-]+$")


def _noise(w: int, h: int, seed: int) -> Image.Image:
    """Deterministic binary-alpha noise with opaque corners, so any 1px offset or bleed shows up."""
    rng = random.Random(seed)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    for y in range(h):
        for x in range(w):
            if rng.random() < 0.7 or (x in (0, w - 1) and y in (0, h - 1)):
                arr[y, x] = (rng.randrange(256), rng.randrange(256), rng.randrange(256), 255)
    return Image.fromarray(arr)


def _master() -> Image.Image:
    """A 16x20 master whose opaque bounds sit off-centre, so the pivot is not the default."""
    im = Image.new("RGBA", (16, 20), (0, 0, 0, 0))
    im.paste((200, 60, 60, 255), (3, 2, 12, 18))
    return im


def _px(token: str) -> int:
    return int(token[:-2]) if token.endswith("px") else int(token)


def _position(value: str) -> tuple[int, int]:
    """`background-position` value -> the atlas `(x, y)` it reveals."""
    x, y = value.split()
    return -_px(x), -_px(y)


def _parse_css(text: str) -> tuple[dict, dict]:
    """Return `(rules, keyframes)`: `{selector: {prop: value}}` and `{name: [(stops, decls)]}`."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    head = re.compile(r"\s*([^{}]+?)\s*\{")

    def decls(body: str) -> dict:
        out = {}
        for part in body.split(";"):
            if part.strip():
                prop, value = part.split(":", 1)
                out[prop.strip()] = value.strip()
        return out

    rules: dict[str, dict] = {}
    keyframes: dict[str, list] = {}
    pos = 0
    while m := head.match(text, pos):
        selector, pos = m.group(1), m.end()
        if selector.startswith("@keyframes"):
            stops = []
            while k := head.match(text, pos):
                end = text.index("}", k.end())
                stops.append(([s.strip() for s in k.group(1).split(",")], decls(text[k.end():end])))
                pos = end + 1
            pos = text.index("}", pos) + 1
            keyframes[selector.split()[1]] = stops
        else:
            end = text.index("}", pos)
            rules[selector] = decls(text[pos:end])
            pos = end + 1
    assert not text[pos:].strip(), f"unparsed CSS: {text[pos:]!r}"
    return rules, keyframes


class _WebExportCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / "frames"
        self.src.mkdir()
        self.sources: dict[str, Image.Image] = {}
        for i, (fname, (w, h)) in enumerate(FRAME_SIZES.items()):
            self.sources[fname] = _noise(w, h, seed=i + 1)
            self.sources[fname].save(self.src / f"hero_{fname}.png")
        self.master = _master()

    def export(self, out: str, name: str = "hero", **kw) -> dict:
        kw.setdefault("animations", ANIMS)
        kw.setdefault("master", self.master)
        src = str(self.src)
        if name != "hero":  # frames are `hero_<frame>.png`: only `<name>_` is stripped, so name them explicitly
            src = {n: str(self.src / f"hero_{n}.png") for n in sorted(FRAME_SIZES, key=_natural_key)}
        return export_sprites(src, str(self.tmp / out), name=name, formats=WEB_FORMATS, **kw)

    def rects(self, res: dict, padding: int = 1) -> dict[str, dict]:
        """Frame rects straight from `pack_atlas`, packed in the order the export used."""
        _atlas, meta = pack_atlas({n: self.sources[n] for n in res["frames"]}, padding=padding)
        return {n: entry["frame"] for n, entry in meta["frames"].items()}

    @staticmethod
    def load(path: str) -> dict:
        return json.loads(Path(path).read_text(encoding="utf-8"))


class WebEngineExportTests(_WebExportCase):
    def test_reports_and_files(self) -> None:
        res = self.export("out")
        out = self.tmp / "out"
        self.assertEqual({p.name for p in out.iterdir()},
                         {"hero_atlas.png", "hero_atlas.json", "hero_pixi.json", "hero_phaser_anims.json",
                          "hero_phaser_atlas.json",
                          "hero.css", "hero_demo.html"})
        self.assertEqual(res["pixi"], {
            "spritesheet_json": str(out / "hero_pixi.json"), "files": [str(out / "hero_pixi.json")],
            "frame_count": len(FRAME_SIZES), "animations": list(ANIMS), "pivot_clamped": [],
            "stability": "stable",
        })
        self.assertEqual(res["phaser"], {
            "atlas_json": str(out / "hero_phaser_atlas.json"), "anims_json": str(out / "hero_phaser_anims.json"),
            "files": [str(out / "hero_phaser_atlas.json"), str(out / "hero_phaser_anims.json")],
            "animations": ["hero_idle", "hero_walk", "hero_attack"],
            "pivot_clamped": [],
            "stability": "stable",
        })
        rep = res["css"]
        self.assertEqual(rep["stylesheet"], str(out / "hero.css"))
        self.assertEqual(rep["demo_html"], str(out / "hero_demo.html"))
        self.assertEqual(rep["files"], [rep["stylesheet"], rep["demo_html"]])
        self.assertEqual(rep["class_prefix"], "m8-hero")
        self.assertEqual(rep["animations"], list(ANIMS))
        self.assertEqual(rep["frame_classes"]["Hurt 1"], "m8-hero--hurt-1")
        self.assertEqual(rep["frame_classes"]["walk_0"], "m8-hero--walk_0")
        self.assertEqual(rep["animation_classes"]["walk"], "m8-hero--anim-walk")
        self.assertEqual(rep["keyframes"]["walk"], "m8-hero-walk")
        for fmt in WEB_FORMATS:
            json.dumps(res[fmt])  # every report is JSON-serializable
            for f in res[fmt]["files"]:
                self.assertTrue(Path(f).is_file())
                self.assertEqual(res["files"].count(f), 1)

    def test_outputs_are_deterministic_and_location_independent(self) -> None:
        self.export("a")
        self.export("b")
        a = {p.name: p.read_bytes() for p in sorted((self.tmp / "a").iterdir())}
        b = {p.name: p.read_bytes() for p in sorted((self.tmp / "b").iterdir())}
        self.assertEqual(a, b)
        for name in ("hero_pixi.json", "hero_phaser_anims.json", "hero_phaser_atlas.json", "hero.css",
                     "hero_demo.html"):
            text = a[name].decode("utf-8")
            self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"), name)
            self.assertNotIn("\r", text, name)
            # Only file names are referenced, never the directory the export was written to.
            self.assertNotIn(str(self.tmp), text, name)
            self.assertNotIn(self.tmp.name, text, name)
        for name in ("hero_pixi.json", "hero_phaser_anims.json", "hero_phaser_atlas.json"):
            data = json.loads(a[name])
            self.assertEqual(a[name].decode("utf-8"), json.dumps(data, indent=2) + "\n")

    def test_pixi_spritesheet(self) -> None:
        res = self.export("out")
        data = self.load(res["pixi"]["spritesheet_json"])
        rects = self.rects(res)
        # The shared feet pivot is measured on the frames the engine draws: `idle` wins over --master (B-T5)
        pivot = pivot_from_master(pivot_reference(self.sources, self.master))
        self.assertEqual(pivot, pivot_from_master(self.sources["idle"]))
        self.assertNotEqual(pivot_from_master(self.master), pivot)  # the fixture tells the two apart
        self.assertEqual(list(data), ["frames", "animations", "meta"])
        self.assertEqual(list(data["frames"]), res["frames"])
        for fname, entry in data["frames"].items():
            w, h = FRAME_SIZES[fname]
            self.assertEqual(entry["frame"], rects[fname], fname)
            self.assertEqual((entry["frame"]["w"], entry["frame"]["h"]), (w, h))
            self.assertIs(entry["rotated"], False)
            self.assertIs(entry["trimmed"], False)
            self.assertEqual(entry["spriteSourceSize"], {"x": 0, "y": 0, "w": w, "h": h})
            self.assertEqual(entry["sourceSize"], {"w": w, "h": h})
            self.assertEqual(entry["anchor"], {"x": round(pivot[0] / w, 6), "y": round(pivot[1] / h, 6)})
            self.assertTrue(0 <= entry["anchor"]["x"] <= 1 and 0 <= entry["anchor"]["y"] <= 1)
        self.assertEqual(data["animations"], {a: spec["frames"] for a, spec in ANIMS.items()})
        self.assertEqual(list(data["animations"]), list(ANIMS))
        for seq in data["animations"].values():
            self.assertTrue(seq and all(f in data["frames"] for f in seq))
        with Image.open(res["atlas"]["image"]) as atlas:
            size = {"w": atlas.width, "h": atlas.height}
        self.assertEqual(data["meta"], {
            "app": "mode8", "format": "RGBA8888", "image": "hero_atlas.png", "size": size, "scale": "1",
            "mode8": {"fps": 8, "pivot": pivot, "animations": {
                "idle": {"fps": 4, "loop": True},
                "walk": {"fps": 12, "loop": True},
                "attack": {"fps": 10, "loop": False},
            }},
        })

    def test_pixi_default_pivot_is_idle_feet_pivot(self) -> None:
        # No master: the feet pivot of the `idle` frame (the Godot scene's reference), not the
        # bottom-centre of the frame canvas.
        res = self.export("out", master=None)
        data = self.load(res["pixi"]["spritesheet_json"])
        pivot = pivot_from_master(self.sources["idle"])
        self.assertEqual(data["meta"]["mode8"]["pivot"], pivot)
        for fname, (w, h) in FRAME_SIZES.items():
            self.assertEqual(data["frames"][fname]["anchor"],
                             {"x": round(pivot[0] / w, 6), "y": round(pivot[1] / h, 6)}, fname)

    def test_phaser_animations(self) -> None:
        res = self.export("out")
        data = self.load(res["phaser"]["anims_json"])
        atlas = self.load(res["phaser"]["atlas_json"])
        rects = self.rects(res)
        # The reused atlas JSON is a TexturePacker JSON hash with the packed rects.
        self.assertEqual({n: e["frame"] for n, e in atlas["frames"].items()}, rects)
        self.assertEqual(atlas["meta"]["image"], "hero_atlas.png")
        self.assertEqual(list(data), ["anims", "globalTimeScale"])
        self.assertEqual(data["globalTimeScale"], 1)
        self.assertEqual([a["key"] for a in data["anims"]], ["hero_idle", "hero_walk", "hero_attack"])
        for anim, (aname, spec) in zip(data["anims"], ANIMS.items()):
            self.assertEqual(list(anim), ["key", "type", "frames", "frameRate", "repeat"])
            self.assertEqual(anim["key"], f"hero_{aname}")
            self.assertEqual(anim["type"], "frame")
            self.assertEqual(anim["frames"], [{"key": "hero", "frame": f} for f in spec["frames"]])
            self.assertTrue(all(f["frame"] in atlas["frames"] for f in anim["frames"]))
            self.assertEqual(anim["frameRate"], spec["fps"])
            self.assertEqual(anim["repeat"], -1 if spec.get("loop", True) else 0)
        self.assertEqual([a["repeat"] for a in data["anims"]], [-1, -1, 0])

    def test_phaser_atlas_anchors_leave_shared_atlas_untouched(self) -> None:
        res = self.export("out")
        shared_bytes = Path(res["atlas"]["json"]).read_bytes()
        shared = json.loads(shared_bytes)
        ph = self.load(res["phaser"]["atlas_json"])
        pivot = pivot_from_master(pivot_reference(self.sources, self.master))  # idle first, then master
        # Same document as the shared atlas, plus exactly one `anchor` per frame.
        self.assertEqual(set(ph), set(shared))
        self.assertEqual(ph["meta"], shared["meta"])
        self.assertEqual(list(ph["frames"]), list(shared["frames"]))
        for fname, entry in ph["frames"].items():
            w, h = FRAME_SIZES[fname]
            anchor = entry.pop("anchor")
            self.assertEqual(entry, shared["frames"][fname], fname)
            self.assertEqual(anchor, {"x": round(min(max(pivot[0], 0), w) / w, 6),
                                      "y": round(min(max(pivot[1], 0), h) / h, 6)}, fname)
        self.assertNotIn("anchor", json.dumps(shared))
        # The shared atlas is byte-identical to an `atlas`-only export of the same frames.
        plain = export_sprites(str(self.src), str(self.tmp / "plain"), name="hero", formats=["atlas"],
                               animations=ANIMS, master=self.master)
        self.assertEqual(Path(plain["atlas"]["json"]).read_bytes(), shared_bytes)

    def test_inferred_animations_use_default_fps_and_one_shots(self) -> None:
        res = self.export("out", animations=None, fps=10)
        inferred = res["animations"]
        self.assertFalse(inferred["attack"]["loop"])
        self.assertTrue(inferred["walk"]["loop"])
        by_key = {a["key"]: a for a in self.load(res["phaser"]["anims_json"])["anims"]}
        self.assertEqual(set(by_key), {f"hero_{a}" for a in inferred})
        for aname, spec in inferred.items():
            self.assertEqual(by_key[f"hero_{aname}"]["frameRate"], spec["fps"])
            self.assertEqual(by_key[f"hero_{aname}"]["repeat"], -1 if spec["loop"] else 0)
            self.assertEqual([f["frame"] for f in by_key[f"hero_{aname}"]["frames"]], spec["frames"])
        self.assertEqual(by_key["hero_walk"]["frameRate"], 10)
        self.assertEqual(by_key["hero_attack"]["repeat"], 0)
        data = self.load(res["pixi"]["spritesheet_json"])
        self.assertEqual(data["animations"], {a: s["frames"] for a, s in inferred.items()})
        self.assertEqual(data["meta"]["mode8"]["fps"], 10)
        self.assertEqual(set(res["css"]["animations"]), set(inferred))

    def test_css_stylesheet(self) -> None:
        for padding in (1, 0):
            with self.subTest(padding=padding):
                res = self.export(f"pad{padding}", padding=padding)
                rep = res["css"]
                text = Path(rep["stylesheet"]).read_text(encoding="utf-8")
                rules, keyframes = _parse_css(text)
                rects = self.rects(res, padding=padding)
                with Image.open(res["atlas"]["image"]) as atlas:
                    aw, ah = atlas.size

                base = rules[".m8-hero"]
                self.assertEqual(base["display"], "inline-block")
                self.assertEqual((base["width"], base["height"]), ("16px", "20px"))
                self.assertEqual(base["background-image"], 'url("hero_atlas.png")')
                self.assertEqual(base["background-repeat"], "no-repeat")
                self.assertEqual(base["background-size"], f"{aw}px {ah}px")
                self.assertRegex(text, r"image-rendering: crisp-edges;\s+image-rendering: pixelated;")
                self.assertNotIn("transform", text)

                self.assertEqual(list(rep["frame_classes"]), res["frames"])
                self.assertEqual(len(set(rep["frame_classes"].values())), len(rects))
                for fname, cls in rep["frame_classes"].items():
                    self.assertRegex(cls, CLASS_RE)
                    rule = rules[f".{cls}"]
                    r = rects[fname]
                    self.assertEqual(_position(rule["background-position"]), (r["x"], r["y"]), fname)
                    self.assertEqual(_px(rule.get("width", base["width"])), r["w"], fname)
                    self.assertEqual(_px(rule.get("height", base["height"])), r["h"], fname)
                    # Only frames that differ from the base size restate it.
                    self.assertEqual("width" in rule, (r["w"], r["h"]) != (16, 20), fname)

                self.assertEqual(set(keyframes), set(rep["keyframes"].values()))
                for aname, spec in ANIMS.items():
                    seq = spec["frames"]
                    n = len(seq)
                    stops = keyframes[rep["keyframes"][aname]]
                    self.assertEqual(len(stops), n, aname)
                    sized = any(FRAME_SIZES[f] != (16, 20) for f in seq)
                    for i, (selectors, decl) in enumerate(stops):
                        self.assertAlmostEqual(float(selectors[0].rstrip("%")), i * 100 / n, places=3)
                        self.assertEqual(selectors[1:], ["100%"] if i == n - 1 else [])
                        r = rects[seq[i]]
                        self.assertEqual(_position(decl["background-position"]), (r["x"], r["y"]))
                        self.assertEqual("width" in decl, sized)
                        if sized:
                            self.assertEqual((_px(decl["width"]), _px(decl["height"])), (r["w"], r["h"]))
                    rule = rules[f".{rep['animation_classes'][aname]}"]
                    self.assertRegex(rep["animation_classes"][aname], CLASS_RE)
                    first = rects[seq[0]]
                    self.assertEqual(_position(rule["background-position"]), (first["x"], first["y"]))
                    self.assertEqual(rule["animation-name"], rep["keyframes"][aname])
                    self.assertEqual(rule["animation-timing-function"], "steps(1, end)")
                    self.assertTrue(rule["animation-duration"].endswith("ms"))
                    self.assertAlmostEqual(float(rule["animation-duration"][:-2]), n * 1000 / spec["fps"], places=3)
                    if spec.get("loop", True):
                        self.assertEqual(rule["animation-iteration-count"], "infinite")
                        self.assertNotIn("animation-fill-mode", rule)
                    else:
                        self.assertEqual(rule["animation-iteration-count"], "1")
                        self.assertEqual(rule["animation-fill-mode"], "forwards")

    def test_css_demo_page(self) -> None:
        res = self.export("out")
        rep = res["css"]
        page = Path(rep["demo_html"]).read_text(encoding="utf-8")
        self.assertTrue(page.startswith("<!DOCTYPE html>\n"))
        self.assertIn('<meta charset="utf-8">', page)
        self.assertIn('<link rel="stylesheet" href="hero.css">', page)
        # Self-contained: no script, no remote resource, no scaling transform on anything.
        for banned in ("<script", "http://", "https://", "//", "transform", "@import"):
            self.assertNotIn(banned, page)
        self.assertEqual(len(re.findall(r"\bdata-frame=", page)), len(FRAME_SIZES))
        for fname, cls in rep["frame_classes"].items():
            self.assertIn(f'<div class="m8-hero {cls}" data-frame="{fname}"></div>', page)
        for aname, cls in rep["animation_classes"].items():
            self.assertRegex(page, rf'<div class="m8-hero {cls}( m8-demo-loop)?" data-anim="{aname}"></div>')
        self.assertIn(css.DEMO_BACKGROUND, page)


class WebEngineContextTests(unittest.TestCase):
    """Writers driven with a hand-built `ExportContext` (awkward names, metadata-only animations)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def ctx(self, name: str, frame_names: list[str], animations: dict | None, drop_meta_animations: bool = False,
            pivot: list[int] | None = None) -> ExportContext:
        frames = {n: _noise(8, 8, seed=i + 1) for i, n in enumerate(frame_names)}
        atlas, meta = pack_atlas(frames, image_name=f"{name}_atlas.png")
        if drop_meta_animations:
            del meta["animations"]
        atlas_png = self.tmp / f"{name}_atlas.png"
        atlas.save(atlas_png)
        return ExportContext(name=name, out_dir=str(self.tmp), frames=frames, atlas=atlas, atlas_png=str(atlas_png),
                             meta=meta, animations=animations or {}, fps=8, palette=None, pivot=pivot, options={})

    def test_animations_fall_back_to_metadata_then_frame_tags(self) -> None:
        names = ["idle", "walk_0", "walk_1", "walk_2"]
        want = {"idle": ["idle"], "walk": ["walk_0", "walk_1", "walk_2"]}
        for drop in (False, True):
            with self.subTest(frame_tags_only=drop):
                ctx = self.ctx("hero", names, None, drop_meta_animations=drop)
                self.assertEqual(len(ctx.meta["meta"]["frameTags"]), 2)
                self.assertEqual(pixi.build(ctx)["animations"], want)
                self.assertEqual({a["key"]: [f["frame"] for f in a["frames"]] for a in phaser.build(ctx)["anims"]},
                                 {f"hero_{a}": seq for a, seq in want.items()})
                self.assertEqual(css.write(ctx)["animations"], list(want))

    def test_unknown_frames_are_dropped_from_animations(self) -> None:
        ctx = self.ctx("hero", ["a", "b"], {"go": {"frames": ["a", "ghost", "b"]}, "gone": ["ghost"], "list": ["b"]})
        data = pixi.build(ctx)
        self.assertEqual(data["animations"], {"go": ["a", "b"], "list": ["b"]})
        self.assertEqual(data["meta"]["mode8"]["animations"],
                         {"go": {"fps": 8, "loop": True}, "list": {"fps": 8, "loop": True}})
        self.assertEqual([a["key"] for a in phaser.build(ctx)["anims"]], ["hero_go", "hero_list"])
        # No pivot on the context: bottom-centre anchors, and the metadata says so honestly.
        self.assertIsNone(data["meta"]["mode8"]["pivot"])
        self.assertEqual(data["frames"]["a"]["anchor"], {"x": 0.5, "y": 1.0})

    def test_awkward_names_yield_safe_unique_css_and_escaped_html(self) -> None:
        name = "Hero #1 (v2)"
        frames = ["A B", "a-b", "a b", 'q"<&>', "ü", "anim-walk"]
        ctx = self.ctx(name, frames, {"walk": ["A B", "a-b"], "Walk": ["a b"], 'x"y': ["ü"]})
        rep = css.write(ctx)
        self.assertEqual(rep["class_prefix"], "m8-hero-1-v2")
        self.assertEqual(rep["frame_classes"], {
            "A B": "m8-hero-1-v2--a-b", "a-b": "m8-hero-1-v2--a-b-2", "a b": "m8-hero-1-v2--a-b-3",
            'q"<&>': "m8-hero-1-v2--q", "ü": "m8-hero-1-v2--frame", "anim-walk": "m8-hero-1-v2--anim-walk",
        })
        # An animation class never collides with a frame class, and keyframe names stay unique.
        self.assertEqual(rep["animation_classes"], {
            "walk": "m8-hero-1-v2--anim-walk-2", "Walk": "m8-hero-1-v2--anim-walk-2-2",
            'x"y': "m8-hero-1-v2--anim-x-y",
        })
        self.assertEqual(rep["keyframes"], {"walk": "m8-hero-1-v2-walk", "Walk": "m8-hero-1-v2-walk-2",
                                            'x"y': "m8-hero-1-v2-x-y"})
        classes = list(rep["frame_classes"].values()) + list(rep["animation_classes"].values())
        self.assertEqual(len(set(classes)), len(classes))
        for cls in classes + list(rep["keyframes"].values()):
            self.assertRegex(cls, CLASS_RE)

        text = Path(rep["stylesheet"]).read_text(encoding="utf-8")
        self.assertEqual(Path(rep["stylesheet"]).name, f"{name}.css")
        rules, keyframes = _parse_css(text)
        self.assertEqual(rules[".m8-hero-1-v2"]["background-image"], 'url("Hero%20%231%20%28v2%29_atlas.png")')
        self.assertEqual(set(keyframes), set(rep["keyframes"].values()))
        for selector in rules:
            self.assertRegex(selector, r"^\.m8-[a-z0-9_-]+$")

        page = Path(rep["demo_html"]).read_text(encoding="utf-8")
        self.assertIn('<link rel="stylesheet" href="Hero%20%231%20%28v2%29.css">', page)
        self.assertIn('data-frame="q&quot;&lt;&amp;&gt;"', page)
        self.assertIn('data-anim="x&quot;y"', page)
        self.assertIn("<title>Hero #1 (v2) - mode8 CSS sprites</title>", page)
        self.assertNotIn('q"<&>', page)

        # The JSON writers keep the original names verbatim.
        self.assertEqual(list(pixi.build(ctx)["frames"]), frames)
        self.assertEqual([a["key"] for a in phaser.build(ctx)["anims"]],
                         [f"{name}_walk", f"{name}_Walk", f'{name}_x"y'])

    def test_empty_atlas_is_rejected(self) -> None:
        ctx = self.ctx("hero", ["a"], None)
        empty = ExportContext(**{**{f: getattr(ctx, f) for f in ctx.__dataclass_fields__}, "meta": {"frames": {}}})
        for mod in (pixi, phaser):
            with self.subTest(engine=mod.__name__), self.assertRaises(ValueError):
                mod.build(empty)
        with self.assertRaises(ValueError):
            css.write(empty)


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args) -> None:  # noqa: A002 - signature fixed by the base class
        pass


@skip_without_browser
class CssChromiumPixelTests(_WebExportCase):
    """Render the exported demo page in real headless Chromium and compare pixels with the sources."""

    def setUp(self) -> None:
        super().setUp()
        # A headless test browser has no business on the desktop session bus. Kept off it, Chromium
        # cannot stall on a desktop service (proxy settings, keyring) before its first HTTP request.
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "disabled:"}):
            self.b = BrowserSession()
        self.addCleanup(self.b.close)

    def serve(self, directory: str) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=directory))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def open_demo(self, res: dict) -> tuple[int, int, int]:
        """Load the demo page, fit the viewport to the whole document; return the page background."""
        b = self.b
        base = self.serve(res["out_dir"])
        b.goto(f"{base}/{quote(os.path.basename(res['css']['demo_html']))}")
        self.assertEqual(b.evaluate("window.devicePixelRatio"), 1)
        # The atlas must really have loaded through the stylesheet's own (percent-encoded) URL.
        loaded = b.evaluate("""(async () => {
            const el = document.querySelector('[data-frame]');
            const url = getComputedStyle(el).backgroundImage.slice(5, -2);
            const im = new Image();
            im.src = url;
            await im.decode();
            return [im.naturalWidth, im.naturalHeight];
        })()""")
        self.assertEqual(loaded, res["atlas"]["size"])
        w, h = b.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
        b.send("Emulation.setDeviceMetricsOverride",
               {"width": max(w, 640), "height": max(h, 480), "deviceScaleFactor": 1, "mobile": False})
        b.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
        color = b.evaluate("getComputedStyle(document.documentElement).backgroundColor")
        r, g, bl = (int(v) for v in re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", color).groups())
        self.assertEqual("#%02x%02x%02x" % (r, g, bl), css.DEMO_BACKGROUND)
        return r, g, bl

    def shot(self) -> np.ndarray:
        with Image.open(io.BytesIO(self.b.screenshot())) as im:
            return np.asarray(im.convert("RGB"))

    def expected(self, fname: str, bg: tuple[int, int, int]) -> np.ndarray:
        """The source frame as it must appear on the page: its pixels, background where alpha == 0."""
        src = np.asarray(self.sources[fname])
        alpha = src[..., 3]
        self.assertTrue(np.isin(alpha, (0, 255)).all())
        self.assertTrue((alpha == 0).any() and (alpha == 255).any())
        return np.where(alpha[..., None] == 255, src[..., :3], np.array(bg, dtype=np.uint8))

    def assert_pixels(self, shot: np.ndarray, rect: list, fname: str, bg: tuple[int, int, int], what: str) -> None:
        x, y, w, h = rect
        for v in rect:
            self.assertEqual(v, int(v), f"{what}: sub-pixel layout {rect}")
        x, y, w, h = int(x), int(y), int(w), int(h)
        self.assertEqual((w, h), self.sources[fname].size, what)
        self.assertTrue(0 <= x and 0 <= y and x + w <= shot.shape[1] and y + h <= shot.shape[0],
                        f"{what}: {rect} is outside the {shot.shape[1]}x{shot.shape[0]} screenshot")
        got = shot[y:y + h, x:x + w]
        want = self.expected(fname, bg)
        bad = np.argwhere((got != want).any(axis=2))
        if len(bad):
            by, bx = (int(v) for v in bad[0])
            self.fail(f"{what}: {len(bad)} of {w * h} pixels differ from the source PNG; first at "
                      f"({bx}, {by}): got {got[by, bx].tolist()}, want {want[by, bx].tolist()}")

    def check_static_frames(self, res: dict, bg: tuple[int, int, int]) -> None:
        rects = self.b.evaluate("""[...document.querySelectorAll('[data-frame]')].map(e => {
            const r = e.getBoundingClientRect();
            return [e.dataset.frame, r.x, r.y, r.width, r.height];
        })""")
        self.assertEqual([r[0] for r in rects], res["frames"])
        self.assertEqual(len(rects), len(self.sources))
        shot = self.shot()
        for fname, *rect in rects:
            self.assert_pixels(shot, rect, fname, bg, f"static frame {fname!r}")

    def check_animations(self, res: dict, bg: tuple[int, int, int], padding: int) -> None:
        b = self.b
        rects = self.rects(res, padding=padding)
        names = b.evaluate("[...document.querySelectorAll('[data-anim]')].map(e => e.dataset.anim)")
        self.assertEqual(names, list(ANIMS))
        b.evaluate("document.getAnimations().forEach(a => a.pause())")
        probe = """(() => {
            const el = document.querySelectorAll('[data-anim]')[%d];
            const anims = el.getAnimations();
            if (anims.length !== 1) throw new Error('expected exactly one animation, got ' + anims.length);
            anims[0].currentTime = %r;
            const cs = getComputedStyle(el), r = el.getBoundingClientRect();
            return [cs.backgroundPositionX, cs.backgroundPositionY, r.x, r.y, r.width, r.height];
        })()"""
        for index, (aname, spec) in enumerate(ANIMS.items()):
            frame_ms = 1000 / spec["fps"]
            for i, fname in enumerate(spec["frames"]):
                r = rects[fname]
                # Just after the frame starts, mid-frame and just before it ends: always this frame.
                for phase in (0.02, 0.98, 0.5):
                    px, py, *box = b.evaluate(probe % (index, (i + phase) * frame_ms))
                    what = f"animation {aname!r} frame {i} ({fname!r}) at phase {phase}"
                    self.assertEqual((px, py), (f"{-r['x']}px", f"{-r['y']}px"), what)
                    self.assertEqual(box[2:], [r["w"], r["h"]], what)
                self.assert_pixels(self.shot(), box, fname, bg, f"animation {aname!r} frame {i} ({fname!r})")

    def check_one_shot_holds_last_frame(self, res: dict, padding: int) -> None:
        """Without the demo's replay override, a one-shot animation plays once and stays on its last frame."""
        rects = self.rects(res, padding=padding)
        rep = res["css"]
        for aname, spec in ANIMS.items():
            got = self.b.evaluate("""(() => {
                const el = document.createElement('div');
                el.className = %s;
                document.body.appendChild(el);
                const cs = getComputedStyle(el);
                const out = [cs.animationIterationCount, cs.animationFillMode, cs.animationTimingFunction];
                const a = el.getAnimations()[0];
                if (%s) a.finish();
                out.push(a.playState, cs.backgroundPositionX, cs.backgroundPositionY, cs.width, cs.height);
                el.remove();
                return out;
            })()""" % (json.dumps(f"{rep['class_prefix']} {rep['animation_classes'][aname]}"),
                       "false" if spec.get("loop", True) else "true"))
            self.assertEqual(got[2], "steps(1)", aname)
            if spec.get("loop", True):
                self.assertEqual(got[:2] + got[3:4], ["infinite", "none", "running"], aname)
            else:
                last = rects[spec["frames"][-1]]
                self.assertEqual(got[:2] + got[3:], ["1", "forwards", "finished", f"{-last['x']}px", f"{-last['y']}px",
                                                     f"{last['w']}px", f"{last['h']}px"], aname)

    def test_demo_page_matches_source_pngs_pixel_for_pixel(self) -> None:
        for name, padding in (("hero", 1), ("Hero-1.v2", 0)):
            with self.subTest(name=name, padding=padding):
                res = self.export(f"out{padding}", name=name, padding=padding)
                bg = self.open_demo(res)
                self.check_static_frames(res, bg)
                self.check_animations(res, bg, padding)
                self.check_one_shot_holds_last_frame(res, padding)

    def test_magnified_previews_are_nearest_neighbour(self) -> None:
        res = self.export("out")
        bg = self.open_demo(res)
        self.b.evaluate("document.getAnimations().forEach(a => { a.pause(); a.currentTime = 1; })")
        zooms = self.b.evaluate("""[...document.querySelectorAll('[data-zoom]')].map(e => {
            const r = e.getBoundingClientRect();
            return [Number(e.dataset.zoom), r.x, r.y, r.width, r.height];
        })""")
        self.assertEqual(len(zooms), len(ANIMS))
        shot = self.shot()
        for (zoom, x, y, w, h), spec in zip(zooms, ANIMS.values()):
            fname = spec["frames"][0]
            want = self.expected(fname, bg).repeat(zoom, axis=0).repeat(zoom, axis=1)
            self.assertEqual(zoom, 4)
            self.assertEqual([x, y, w, h], [int(x), int(y), want.shape[1], want.shape[0]], fname)
            got = shot[int(y):int(y) + int(h), int(x):int(x) + int(w)]
            self.assertTrue(np.array_equal(got, want),
                            f"magnified {fname!r} is not an exact {zoom}x nearest-neighbour copy")


class PixiMixedSizeRegressionTests(unittest.TestCase):
    """Mixed frame sizes must never put a pixi anchor outside its sprite (review regression)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / "frames"
        self.src.mkdir()

        def mk(name: str, w: int, h: int, color) -> None:
            im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            im.paste(color, (2, 2, w - 2, h - 1))
            im.save(self.src / f"{name}.png")

        # `jump` (24x32) sorts first, so it is the pivot reference: [12, 31].
        mk("walk_0", 16, 16, (255, 0, 0, 255))
        mk("walk_1", 16, 16, (0, 255, 0, 255))
        mk("jump", 24, 32, (0, 0, 255, 255))

    def test_anchors_stay_inside_every_frame(self) -> None:
        res = export_sprites(str(self.src), str(self.tmp / "out"), name="hero", formats=["pixi", "godot_scene"])
        data = json.loads(Path(res["pixi"]["spritesheet_json"]).read_text(encoding="utf-8"))
        pivot = res["godot_scene"]["pivot"]
        self.assertEqual(data["meta"]["mode8"]["pivot"], pivot)
        self.assertEqual(pivot, [12, 31])
        for fname, entry in data["frames"].items():
            a = entry["anchor"]
            self.assertTrue(0 <= a["x"] <= 1 and 0 <= a["y"] <= 1, (fname, a))
        # Frames are top-left aligned like Godot's SpriteFrames: the pivot pixel is shared and
        # clamped into frames it does not fit.
        self.assertEqual(data["frames"]["jump"]["anchor"], {"x": 0.5, "y": round(31 / 32, 6)})
        self.assertEqual(data["frames"]["walk_0"]["anchor"], {"x": 0.75, "y": 1.0})
        self.assertEqual(res["pixi"]["pivot_clamped"], ["walk_0", "walk_1"])

    def test_frame_pivot_helpers(self) -> None:
        from mode8 import engines

        ctx = engines.ExportContext(
            name="h", out_dir=".", frames={}, atlas=Image.new("RGBA", (1, 1)), atlas_png="h_atlas.png",
            meta={"frames": {"a": {"frame": {"x": 0, "y": 0, "w": 8, "h": 8}},
                             "b": {"frame": {"x": 0, "y": 0, "w": 32, "h": 32}}}},
            animations={}, fps=8, palette=None, pivot=[-3, 20], options={},
        )
        self.assertEqual(engines.frame_pivot(ctx, 8, 8), (0.0, 8.0))
        self.assertEqual(engines.frame_anchor(ctx, 8, 8), (0.0, 1.0))
        self.assertEqual(engines.frame_anchor(ctx, 32, 32), (0.0, 20 / 32))
        self.assertEqual(engines.clamped_frames(ctx), ["a", "b"])
        none = dataclasses.replace(ctx, pivot=None)
        self.assertEqual(engines.frame_pivot(none, 9, 8), (4.0, 8.0))
        self.assertEqual(engines.clamped_frames(none), [])


if __name__ == "__main__":
    unittest.main()
