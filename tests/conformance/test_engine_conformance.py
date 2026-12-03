"""Engine conformance: the `pixi` / `phaser` exports load in the real, pinned engine builds.

A multi-animation sprite (mixed frame sizes, a repeated frame, a one-shot animation and a frame whose
feet pivot has to be clamped) is exported with `export_sprites(formats=["pixi", "phaser"])`. The out
dir and the engine bundles from `node_modules` (versions pinned in `package.json` /
`package-lock.json`) are served from a local `http.server` on an ephemeral 127.0.0.1 port, and a
headless Chromium page (`tests/browser_harness.py`) checks that

* PixiJS v8 `Assets.load("<name>_pixi.json")` returns a `Spritesheet` whose `animations.<anim>` have
  the right frame count / order, whose textures carry the packed frame rects and the feet pivot as
  `defaultAnchor`, and that an `AnimatedSprite` built from them picks that anchor up;
* PixiJS v8 `Assets.load("<font>.fnt")` parses the `mode8 font` AngelCode BMFont text export into a
  `BitmapFont` with every glyph's rect / advance and the line height from the `.fnt`;
* Phaser 3 (HEADLESS renderer) loads `<name>_phaser_atlas.json` via `load.atlas` and
  `<name>_phaser_anims.json` via `load.animation`, after which every texture frame carries the feet
  pivot as its custom pivot (`customPivot` / `pivotX` / `pivotY`, from the per-frame `anchor`), a
  sprite created on a frame takes it as its `originX` / `originY`, `this.anims.exists(key)` holds for
  every key with the right frames, `frameRate` and `repeat`, and a sprite can play each one (its
  origin following the current frame's pivot).

Opt-in: runs only with ``MODE8_CONFORMANCE=1`` after ``npm ci`` in ``tests/conformance`` (and a
working headless Chromium); skipped otherwise, so the default ``unittest discover -s tests`` run
stays offline.
"""
from __future__ import annotations

import functools
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from browser_harness import BrowserSession, skip_without_browser  # noqa: E402
from mode8.boxes import pivot_from_master  # noqa: E402
from mode8.export import export_sprites  # noqa: E402
from mode8.font import GLYPHS, export_font  # noqa: E402

NODE_MODULES = HERE / "node_modules"
BUNDLES = {
    "pixi.min.js": NODE_MODULES / "pixi.js" / "dist" / "pixi.min.js",
    "phaser.min.js": NODE_MODULES / "phaser" / "dist" / "phaser.min.js",
}
ENABLED = os.environ.get("MODE8_CONFORMANCE", "").strip() == "1"

NAME = "hero"
# Frame name -> size. `attack` is wider than the rest; `crouch` is shorter than the feet pivot's y,
# so its anchor has to be clamped into the frame.
FRAME_SIZES = {"idle": (16, 20), "walk_0": (16, 20), "walk_1": (16, 20), "walk_2": (16, 20),
               "attack": (24, 20), "crouch": (16, 12)}
ANIMS = {
    "idle": {"frames": ["idle"], "fps": 4},
    "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_1"], "fps": 12},
    "attack": {"frames": ["attack", "crouch"], "fps": 10, "loop": False},
}

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>mode8 conformance</title></head>
<body>
<script src="vendor/pixi.min.js"></script>
<script src="vendor/phaser.min.js"></script>
</body></html>
"""

PIXI_PROBE = """
(async () => {
  const sheet = await PIXI.Assets.load(%(url)s);
  const tex = (t) => ({
    frame: {x: t.frame.x, y: t.frame.y, w: t.frame.width, h: t.frame.height},
    anchor: t.defaultAnchor ? {x: t.defaultAnchor.x, y: t.defaultAnchor.y} : null,
    source: {w: t.source.width, h: t.source.height},
  });
  const textures = {};
  for (const [k, t] of Object.entries(sheet.textures)) textures[k] = tex(t);
  const animations = {};
  const sprites = {};
  for (const [k, list] of Object.entries(sheet.animations)) {
    animations[k] = list.map((t) => Object.keys(sheet.textures).find((n) => sheet.textures[n] === t));
    const s = new PIXI.AnimatedSprite(list);
    sprites[k] = {anchor: {x: s.anchor.x, y: s.anchor.y}, totalFrames: s.totalFrames};
  }
  return {
    version: PIXI.VERSION,
    isSpritesheet: sheet instanceof PIXI.Spritesheet,
    textures, animations, sprites,
    mode8: sheet.data.meta.mode8,
  };
})()
"""

PIXI_FONT_PROBE = """
(async () => {
  const font = await PIXI.Assets.load(%(url)s);
  const chars = {};
  for (const [ch, c] of Object.entries(font.chars)) {
    const f = c.texture.frame;
    chars[ch.codePointAt(0)] = {x: f.x, y: f.y, w: f.width, h: f.height, xAdvance: c.xAdvance};
  }
  const text = new PIXI.BitmapText({text: "Mode 8", style: {fontFamily: font.fontFamily}});
  return {isBitmapFont: font instanceof PIXI.BitmapFont, lineHeight: font.lineHeight,
          family: font.fontFamily, chars, textWidth: text.width,
          resolvesToLoadedFont: PIXI.BitmapFontManager.getFont(text.text, text.style) === font};
})()
"""

PHASER_PROBE = """
new Promise((resolve, reject) => {
  const errors = [];
  const name = %(name)s;
  const keys = %(keys)s;
  const frameNames = %(frames)s;
  const timer = setTimeout(() => reject(new Error("Phaser scene never reached create()")), 15000);
  new Phaser.Game({
    type: Phaser.HEADLESS,
    width: 64, height: 64,
    banner: false,
    audio: {noAudio: true},
    scene: {
      preload() {
        this.load.on("loaderror", (file) => errors.push(file.key + ": " + file.src));
        this.load.atlas(name, %(png)s, %(atlas)s);
        this.load.animation(name + "_anims", %(anims)s);
      },
      create() {
        clearTimeout(timer);
        const tex = this.textures.get(name);
        const atlasFrames = {};
        for (const f of frameNames) {
          const fr = tex.has(f) ? tex.get(f) : null;
          atlasFrames[f] = fr ? {x: fr.cutX, y: fr.cutY, w: fr.cutWidth, h: fr.cutHeight,
                                 customPivot: fr.customPivot, pivotX: fr.pivotX, pivotY: fr.pivotY} : null;
          if (fr) {
            const s = this.add.sprite(0, 0, name, f);
            atlasFrames[f].origin = {x: s.originX, y: s.originY};
          }
        }
        const anims = {};
        for (const key of keys) {
          const exists = this.anims.exists(key);
          const a = exists ? this.anims.get(key) : null;
          let played = null;
          let origin = null;
          if (a) {
            const s = this.add.sprite(0, 0, name).play(key);
            played = s.anims.currentFrame ? s.anims.currentFrame.textureFrame : null;
            origin = {x: s.originX, y: s.originY};
          }
          anims[key] = {
            exists,
            frames: a ? a.frames.map((f) => ({key: f.textureKey, frame: f.textureFrame})) : null,
            frameRate: a ? a.frameRate : null,
            repeat: a ? a.repeat : null,
            played,
            origin,
          };
        }
        const allKeys = this.anims.anims.keys ? this.anims.anims.keys() : [];
        resolve({version: Phaser.VERSION, renderType: this.game.config.renderType,
                 textureLoaded: this.textures.exists(name), atlasFrames, anims, allKeys, errors});
        this.game.destroy(false);
      },
    },
  });
})
"""


def _noise(w: int, h: int, seed: int) -> Image.Image:
    rng = random.Random(seed)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    for y in range(h):
        for x in range(w):
            if rng.random() < 0.7:
                arr[y, x] = (rng.randrange(256), rng.randrange(256), rng.randrange(256), 255)
    return Image.fromarray(arr)


def _master() -> Image.Image:
    """The idle frame: opaque bounds off-centre, so the feet pivot is not the default."""
    im = Image.new("RGBA", FRAME_SIZES["idle"], (0, 0, 0, 0))
    im.paste((200, 60, 60, 255), (3, 2, 12, 18))
    return im


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass


def _skip_reason() -> str | None:
    if not ENABLED:
        return "engine conformance is opt-in: set MODE8_CONFORMANCE=1 (and run `npm ci` in tests/conformance)"
    missing = [str(p) for p in BUNDLES.values() if not p.is_file()]
    if missing:
        return "engine bundles missing (run `npm ci` in tests/conformance): " + ", ".join(missing)
    return None


def _skip_unless_enabled(cls):
    reason = _skip_reason()
    return unittest.skip(reason)(cls) if reason else skip_without_browser(cls)


@_skip_unless_enabled
class EngineConformanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="mode8-conformance-")
        root = Path(cls.tmp)
        src = root / "frames"
        src.mkdir()
        images = {"idle": _master()}
        for i, (fname, (w, h)) in enumerate(FRAME_SIZES.items()):
            images.setdefault(fname, _noise(w, h, 100 + i))
        for fname, im in images.items():
            im.save(src / f"{NAME}_{fname}.png")
        cls.images = images

        out = root / "site" / "out"
        cls.report = export_sprites(str(src), str(out), name=NAME, formats=["pixi", "phaser"],
                                    animations=ANIMS, fps=8)
        vendor = root / "site" / "vendor"
        vendor.mkdir()
        for fname, path in BUNDLES.items():
            shutil.copyfile(path, vendor / fname)
        cls.font_report = export_font(str(out / "font"), name="pixel", color="#f8f8f8", outline="#000000", scale=2)
        (root / "site" / "index.html").write_text(PAGE, encoding="utf-8")

        cls.atlas = json.loads((out / f"{NAME}_atlas.json").read_text(encoding="utf-8"))
        handler = functools.partial(_QuietHandler, directory=str(root / "site"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"

        cls.browser = BrowserSession()
        cls.browser.goto(cls.base + "index.html")
        cls.browser.wait_for("typeof PIXI === 'object' && typeof Phaser === 'object'", timeout=20)

    @classmethod
    def tearDownClass(cls):
        browser = getattr(cls, "browser", None)
        if browser is not None:
            browser.close()
        server = getattr(cls, "server", None)
        if server is not None:
            server.shutdown()
            server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ expectations

    def _rect(self, fname: str) -> dict:
        fr = self.atlas["frames"][fname]["frame"]
        return {k: int(fr[k]) for k in ("x", "y", "w", "h")}

    def _expected_anchor(self, fname: str) -> tuple[float, float]:
        # Independent of the writer: the feet pivot of the idle frame, in each top-left aligned
        # frame's own pixels, clamped into the frame and normalized.
        px, py = pivot_from_master(self.images["idle"])
        w, h = FRAME_SIZES[fname]
        return min(max(px, 0), w) / w, min(max(py, 0), h) / h

    # ------------------------------------------------------------------ PixiJS

    def test_pixi_assets_load_spritesheet(self):
        res = self.browser.evaluate(PIXI_PROBE % {"url": json.dumps(f"out/{NAME}_pixi.json")}, timeout=30)
        self.assertTrue(res["version"].startswith("8."), res["version"])
        self.assertTrue(res["isSpritesheet"])
        self.assertEqual(set(res["textures"]), set(FRAME_SIZES))
        atlas_size = self.atlas["meta"]["size"]
        for fname, tex in res["textures"].items():
            with self.subTest(frame=fname):
                self.assertEqual(tex["frame"], self._rect(fname))
                self.assertEqual(tex["source"], {"w": atlas_size["w"], "h": atlas_size["h"]})
                self.assertIsNotNone(tex["anchor"], "Spritesheet did not set defaultAnchor")
                ax, ay = self._expected_anchor(fname)
                self.assertAlmostEqual(tex["anchor"]["x"], ax, places=5)
                self.assertAlmostEqual(tex["anchor"]["y"], ay, places=5)
        # The crouch frame is shorter than the pivot: its anchor is clamped to the bottom edge.
        self.assertEqual(res["textures"]["crouch"]["anchor"]["y"], 1)
        self.assertEqual(self.report["pixi"]["pivot_clamped"], ["crouch"])

        self.assertEqual(set(res["animations"]), set(ANIMS))
        for aname, spec in ANIMS.items():
            with self.subTest(animation=aname):
                self.assertEqual(res["animations"][aname], spec["frames"])
                self.assertEqual(res["sprites"][aname]["totalFrames"], len(spec["frames"]))
                ax, ay = self._expected_anchor(spec["frames"][0])
                self.assertAlmostEqual(res["sprites"][aname]["anchor"]["x"], ax, places=5)
                self.assertAlmostEqual(res["sprites"][aname]["anchor"]["y"], ay, places=5)
                meta = res["mode8"]["animations"][aname]
                self.assertEqual(meta, {"fps": spec["fps"], "loop": spec.get("loop", True)})

    def test_pixi_loads_bmfont_text(self):
        fnt = Path(self.font_report["fnt"]).read_text(encoding="utf-8")
        expected, common, face = {}, {}, ""
        for line in fnt.splitlines():
            tag, _, rest = line.partition(" ")
            fields = dict(tok.split("=", 1) for tok in rest.split() if "=" in tok)
            if tag == "char":
                expected[int(fields["id"])] = {"x": int(fields["x"]), "y": int(fields["y"]),
                                               "w": int(fields["width"]), "h": int(fields["height"]),
                                               "xAdvance": int(fields["xadvance"])}
            elif tag == "common":
                common = fields
            elif tag == "info":
                face = fields["face"].strip('"')
        self.assertEqual(len(expected), len(GLYPHS))
        res = self.browser.evaluate(PIXI_FONT_PROBE % {"url": json.dumps("out/font/pixel.fnt")}, timeout=30)
        self.assertTrue(res["isBitmapFont"])
        self.assertEqual(res["family"], face)
        self.assertEqual(res["lineHeight"], int(common["lineHeight"]))
        # `new BitmapText({style: {fontFamily: <face>}})` resolves the loaded font and lays text out.
        self.assertTrue(res["resolvesToLoadedFont"])
        self.assertGreater(res["textWidth"], 0)
        got = {int(k): v for k, v in res["chars"].items()}
        self.assertEqual(set(got), set(expected))
        for code, rect in expected.items():
            with self.subTest(char=chr(code)):
                self.assertEqual(got[code], rect)

    # ------------------------------------------------------------------ Phaser

    def test_phaser_atlas_and_animation_json(self):
        keys = [f"{NAME}_{a}" for a in ANIMS]
        probe = PHASER_PROBE % {
            "name": json.dumps(NAME), "keys": json.dumps(keys), "frames": json.dumps(list(FRAME_SIZES)),
            "png": json.dumps(f"out/{NAME}_atlas.png"), "atlas": json.dumps(f"out/{NAME}_phaser_atlas.json"),
            "anims": json.dumps(f"out/{NAME}_phaser_anims.json"),
        }
        res = self.browser.evaluate(probe, timeout=30)
        self.assertTrue(res["version"].startswith("3."), res["version"])
        self.assertEqual(res["errors"], [])
        self.assertTrue(res["textureLoaded"])
        for fname in FRAME_SIZES:
            with self.subTest(frame=fname):
                got = dict(res["atlasFrames"][fname])
                pivot = {k: got.pop(k) for k in ("customPivot", "pivotX", "pivotY")}
                origin = got.pop("origin")
                self.assertEqual(got, self._rect(fname))
                ax, ay = self._expected_anchor(fname)
                self.assertTrue(pivot["customPivot"], "Phaser did not read the per-frame anchor")
                self.assertAlmostEqual(pivot["pivotX"], ax, places=5)
                self.assertAlmostEqual(pivot["pivotY"], ay, places=5)
                self.assertAlmostEqual(origin["x"], ax, places=5)
                self.assertAlmostEqual(origin["y"], ay, places=5)
        # The crouch frame is shorter than the pivot: its anchor is clamped to the bottom edge.
        self.assertEqual(res["atlasFrames"]["crouch"]["pivotY"], 1)
        self.assertEqual(self.report["phaser"]["pivot_clamped"], ["crouch"])
        for aname, spec in ANIMS.items():
            key = f"{NAME}_{aname}"
            with self.subTest(animation=key):
                got = res["anims"][key]
                self.assertTrue(got["exists"], f"this.anims.exists({key!r}) is false")
                self.assertEqual(got["frames"], [{"key": NAME, "frame": f} for f in spec["frames"]])
                self.assertEqual(got["frameRate"], spec["fps"])
                self.assertEqual(got["repeat"], -1 if spec.get("loop", True) else 0)
                self.assertEqual(got["played"], spec["frames"][0])
                ax, ay = self._expected_anchor(spec["frames"][0])
                self.assertAlmostEqual(got["origin"]["x"], ax, places=5)
                self.assertAlmostEqual(got["origin"]["y"], ay, places=5)


if __name__ == "__main__":
    unittest.main()
