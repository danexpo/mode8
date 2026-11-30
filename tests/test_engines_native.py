"""Tests for the native engine writers: `love2d` (Lua module), `indexed` (palettized PNG + .hex)
and the experimental `unity` (`TextureImporter` .meta), exercised through `export_sprites`.

When `luac` / `lua` are on PATH the generated Lua is syntax-checked and executed for real.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from mode8.engines import ExportContext
from mode8.engines import indexed as indexed_engine
from mode8.engines import love2d as love2d_engine
from mode8.engines import unity as unity_engine
from mode8.export import export_sprites

RED, GREEN, BLUE, GOLD = (200, 40, 40), (40, 160, 60), (50, 80, 200), (220, 200, 40)
PALETTE = [GOLD, RED, (12, 34, 56), GREEN, BLUE]  # deliberately unsorted, with one unused colour
BLACK = (0, 0, 0)
FRAME_SPECS = [  # (file stem, body colour, accent colour)
    ("idle_0", RED, GOLD),
    ("idle_1", RED, GREEN),
    ("walk_0", GREEN, BLUE),
    ("walk_1", GREEN, RED),
    ("walk_2", BLUE, GOLD),
    ("jump_0", GOLD, BLUE),
]
FILES = ("hero.lua", "hero_indexed.png", "hero.hex", "hero_atlas.png.meta")
LUAC = shutil.which("luac")
LUA = shutil.which("lua")


def _cell(w: int, h: int, body, accent, shift: int = 0) -> Image.Image:
    """A small opaque sprite: black outline, solid body, one accent pixel, transparent margin."""
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = im.load()
    for y in range(3, h - 1):
        for x in range(2 + shift, w - 2 + shift):
            edge = y in (3, h - 2) or x in (2 + shift, w - 3 + shift)
            px[x, y] = (*BLACK, 255) if edge else (*body, 255)
    px[w // 2, h // 2] = (*accent, 255)
    return im


def _pixels(im: Image.Image) -> list[tuple[int, int, int, int]]:
    """Row-major RGBA pixel tuples (stdlib-only replacement for the deprecated `getdata`)."""
    raw = im.convert("RGBA").tobytes()
    return [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4)]


def _ctx(atlas: Image.Image, palette=None, **opts) -> ExportContext:
    return ExportContext(
        name="probe", out_dir=".", frames={"f": atlas}, atlas=atlas, atlas_png="probe_atlas.png",
        meta={"frames": {"f": {"frame": {"x": 0, "y": 0, "w": atlas.width, "h": atlas.height}}}},
        animations={}, fps=8, palette=palette, pivot=[atlas.width // 2, atlas.height], options=opts,
    )


def _parse_unity_meta(text: str) -> dict:
    """Minimal stdlib structural parse of the fields the tests care about."""
    top = {}
    for key in ("fileFormatVersion", "guid", "textureType", "spriteMode", "spritePixelsToUnits",
                "alphaIsTransparency"):
        m = re.search(rf"^(?:  )?{key}: (\S+)$", text, re.M)
        top[key] = m.group(1) if m else None
    for key in ("filterMode", "enableMipMap", "textureCompression"):
        m = re.search(rf"^ {{4}}{key}: (\S+)$", text, re.M)
        top[key] = m.group(1) if m else None
    top["TextureImporter"] = bool(re.search(r"^TextureImporter:$", text, re.M))

    id_table = dict(
        (m.group(2), int(m.group(1)))
        for m in re.finditer(r"^  - first:\n      213: (-?\d+)\n    second: (\S+)$", text, re.M)
    )
    sprites = []
    block = text.split("    sprites:\n", 1)[1]
    for chunk in block.split("    - serializedVersion: 2\n")[1:]:
        get = lambda k, c=chunk: re.search(rf"^ +{k}: (\S+)$", c, re.M).group(1)  # noqa: E731
        piv = re.search(r"^      pivot: \{x: ([-\d.]+), y: ([-\d.]+)\}$", chunk, re.M)
        sprites.append({
            "name": get("name"), "x": int(get("x")), "y": int(get("y")),
            "width": int(get("width")), "height": int(get("height")),
            "alignment": int(get("alignment")),
            "pivot": (float(piv.group(1)), float(piv.group(2))),
            "internalID": int(get("internalID")), "spriteID": get("spriteID"),
        })
    names_tbl = dict(
        (m.group(1), int(m.group(2)))
        for m in re.finditer(r"^      (\S+): (-?\d+)$", text.split("    nameFileIdTable:\n", 1)[1], re.M)
    )
    return {"top": top, "id_table": id_table, "sprites": sprites, "name_table": names_tbl}


class NativeEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="mode8-native-"))
        cls.frames_dir = cls.tmp / "frames"
        cls.frames_dir.mkdir()
        for i, (stem, body, accent) in enumerate(FRAME_SPECS):
            _cell(16, 20, body, accent, shift=i % 2).save(cls.frames_dir / f"hero_{stem}.png")
        cls.kw = dict(name="hero", formats=["love2d", "indexed", "unity"], palette=PALETTE,
                      engine_options={"pixels_per_unit": 32})
        cls.a_dir, cls.b_dir = cls.tmp / "a", cls.tmp / "b"
        cls.res = export_sprites(str(cls.frames_dir), str(cls.a_dir), **cls.kw)
        cls.res_b = export_sprites(str(cls.frames_dir), str(cls.b_dir), **cls.kw)
        cls.meta = json.loads((cls.a_dir / "hero_atlas.json").read_text(encoding="utf-8"))
        with Image.open(cls.a_dir / "hero_atlas.png") as im:
            cls.atlas = im.convert("RGBA")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ----------------------------------------------------------------- shared
    def test_reports_and_files(self) -> None:
        for fmt in ("love2d", "indexed", "unity"):
            self.assertIn(fmt, self.res)
            json.dumps(self.res[fmt])
            for f in self.res[fmt]["files"]:
                self.assertTrue(Path(f).is_file(), f)
                self.assertIn(f, self.res["files"])
        # BC-T5e: LOVE also writes the MIT runtime helper; Unity writes one clip per animation and a controller.
        self.assertEqual(self.res["love2d"]["files"],
                         [str(self.a_dir / "hero.lua"), str(self.a_dir / "mode8_sprite.lua")])
        self.assertEqual(self.res["love2d"]["runtime_lua"], str(self.a_dir / "mode8_sprite.lua"))
        self.assertEqual(self.res["indexed"]["files"],
                         [str(self.a_dir / "hero_indexed.png"), str(self.a_dir / "hero.hex")])
        clips = [str(self.a_dir / f"hero_{a}.anim{ext}")
                 for a in sorted(self.meta["animations"]) for ext in ("", ".meta")]
        self.assertEqual(self.res["unity"]["files"],
                         [str(self.a_dir / "hero_atlas.png.meta"), *clips,
                          str(self.a_dir / "hero.controller"), str(self.a_dir / "hero.controller.meta")])
        self.assertEqual(sorted(self.res["unity"]["clips"]), sorted(self.meta["animations"]))
        self.assertEqual(self.res["unity"]["controller"], str(self.a_dir / "hero.controller"))

    def test_deterministic_outputs(self) -> None:
        for fname in FILES:
            self.assertEqual((self.a_dir / fname).read_bytes(), (self.b_dir / fname).read_bytes(), fname)
        self.assertEqual(self.res["unity"]["guid"], self.res_b["unity"]["guid"])

    # ----------------------------------------------------------------- love2d
    def test_love2d_report(self) -> None:
        rep = self.res["love2d"]
        self.assertEqual(rep["module_lua"], str(self.a_dir / "hero.lua"))
        self.assertEqual(rep["frame_count"], len(FRAME_SPECS))
        self.assertEqual(rep["animations"], list(self.meta["animations"]))

    def test_love2d_source_shape(self) -> None:
        src = (self.a_dir / "hero.lua").read_text(encoding="utf-8")
        self.assertIn("\nreturn {\n", src)
        self.assertIn('  image = "hero_atlas.png",', src)
        self.assertIn(f"  width = {self.atlas.width},", src)
        self.assertIn("  fps = 8,", src)
        order = re.findall(r'^    "([^"]+)",$', src, re.M)
        self.assertEqual(order, list(self.meta["frames"]))

    @unittest.skipUnless(LUAC, "luac not on PATH")
    def test_love2d_luac_syntax(self) -> None:
        proc = subprocess.run([LUAC, "-p", str(self.a_dir / "hero.lua")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipUnless(LUA, "lua not on PATH")
    def test_love2d_lua_runtime(self) -> None:
        q = love2d_engine.lua_string
        size = self.meta["meta"]["size"]
        lines = [
            f"local t = dofile({q(self.a_dir / 'hero.lua')})",
            'assert(t.image == "hero_atlas.png", "image")',
            f"assert(t.width == {size['w']} and t.height == {size['h']}, 'size')",
            "assert(t.fps == 8, 'fps')",
            f"assert(#t.order == {len(self.meta['frames'])}, 'order length')",
            "assert(type(t.pivot.x) == 'number' and type(t.pivot.y) == 'number', 'pivot')",
        ]
        for i, (fname, entry) in enumerate(self.meta["frames"].items(), start=1):
            fr = entry["frame"]
            lines.append(f"assert(t.order[{i}] == {q(fname)}, 'order ' .. {i})")
            lines.append(
                f"do local r = t.frames[{q(fname)}]; assert(r.x == {fr['x']} and r.y == {fr['y']} "
                f"and r.w == {fr['w']} and r.h == {fr['h']}, 'rect ' .. {q(fname)}) end"
            )
        n_anims = 0
        for aname, anim in self.meta["animations"].items():
            n_anims += 1
            loop = "true" if anim["loop"] else "false"
            lines.append(
                f"do local a = t.animations[{q(aname)}]; assert(#a.frames == {len(anim['frames'])}, "
                f"'frames ' .. {q(aname)}); assert(a.loop == {loop}, 'loop ' .. {q(aname)}); "
                f"assert(a.fps == {anim['fps']}, 'fps ' .. {q(aname)}) end"
            )
            for j, f in enumerate(anim["frames"], start=1):
                lines.append(f"assert(t.animations[{q(aname)}].frames[{j}] == {q(f)})")
        lines += [
            "local n = 0; for _ in pairs(t.animations) do n = n + 1 end",
            f"assert(n == {n_anims}, 'animation count')",
            "io.write('ok')",
        ]
        proc = subprocess.run([LUA, "-e", "\n".join(lines)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "ok")
        # the fixture really exercises a non-looping one-shot animation
        self.assertIn(False, [a["loop"] for a in self.meta["animations"].values()])

    def test_love2d_escapes_hostile_names(self) -> None:
        names = ['q"uote', "back\\slash", "new\nline", "tab\tnul\x00", "]]long[[", "ü✓", "1digit\x01" + "2"]
        frame = _cell(8, 8, RED, GOLD)
        meta = {"frames": {}, "animations": {'an"im\\': {"frames": names[:2], "fps": 6, "loop": False}}}
        for i, n in enumerate(names):
            meta["frames"][n] = {"frame": {"x": i * 8, "y": 0, "w": 8, "h": 8}}
        out = self.tmp / "hostile"
        out.mkdir(exist_ok=True)
        ctx = ExportContext(name="odd", out_dir=str(out), frames={n: frame for n in names}, atlas=frame,
                            atlas_png=str(out / 'we"ird\\atlas.png'), meta=meta, animations={}, fps=8,
                            palette=None, pivot=None, options={})
        rep = love2d_engine.write(ctx)
        path = rep["module_lua"]
        if LUAC:
            proc = subprocess.run([LUAC, "-p", path], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        if LUA:
            script = (
                f"local t = dofile({love2d_engine.lua_string(path)})\n"
                "local function hx(s) return (s:gsub('.', function(c) return string.format('%02x', c:byte()) end)) end\n"
                "for _, n in ipairs(t.order) do io.write(hx(n), '\\n') end\n"
                "io.write(hx(t.image), '\\n')\n"
                "for k, a in pairs(t.animations) do io.write(hx(k), ' ', #a.frames, '\\n') end\n"
            )
            proc = subprocess.run([LUA, "-e", script], capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            got = proc.stdout.decode("ascii").splitlines()
            want = [n.encode("utf-8").hex() for n in names]
            want += ['we"ird\\atlas.png'.encode().hex(), 'an"im\\'.encode().hex() + " 2"]
            self.assertEqual(got, want)

    # ---------------------------------------------------------------- indexed
    def test_indexed_png_roundtrip(self) -> None:
        with Image.open(self.a_dir / "hero_indexed.png") as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.mode, "P")
            self.assertEqual(im.info.get("transparency"), 0)
            self.assertEqual(im.getpalette()[:3], [0, 0, 0])
            back = im.convert("RGBA")
        want = [(0, 0, 0, 0) if p[3] == 0 else p for p in _pixels(self.atlas)]
        self.assertEqual(back.size, self.atlas.size)
        self.assertEqual(_pixels(back), want)

    def test_indexed_hex_palette_order(self) -> None:
        lines = (self.a_dir / "hero.hex").read_text(encoding="ascii").splitlines()
        # project order first, then the atlas' outline black appended as an opaque entry
        expect = ["{:02x}{:02x}{:02x}".format(*c) for c in PALETTE] + ["000000"]
        self.assertEqual(lines, expect)
        for line in lines:
            self.assertRegex(line, r"\A[0-9a-f]{6}\Z")
        with Image.open(self.a_dir / "hero_indexed.png") as im:
            pal = im.getpalette()
        for i, line in enumerate(lines, start=1):
            self.assertEqual(bytes(pal[i * 3:i * 3 + 3]).hex(), line)
        rep = self.res["indexed"]
        self.assertEqual(rep["colors"], len(expect))
        self.assertEqual(rep["transparent_index"], 0)
        self.assertEqual(rep["png"], str(self.a_dir / "hero_indexed.png"))
        self.assertEqual(rep["hex"], str(self.a_dir / "hero.hex"))

    def test_indexed_palette_with_black_keeps_project_order(self) -> None:
        pal = [BLUE, BLACK, RED, GREEN, GOLD]
        out = self.tmp / "with_black"
        export_sprites(str(self.frames_dir), str(out), name="hero", formats=["indexed"], palette=pal)
        lines = (out / "hero.hex").read_text(encoding="ascii").splitlines()
        self.assertEqual(lines, ["{:02x}{:02x}{:02x}".format(*c) for c in pal])

    def test_indexed_outline_black_can_be_disallowed(self) -> None:
        with self.assertRaisesRegex(ValueError, "#000000"):
            indexed_engine.build_palette(_ctx(self.atlas, palette=PALETTE, allow_outline_black=False))

    def test_indexed_off_palette_pixel_raises(self) -> None:
        bad = self.atlas.copy()
        bad.putpixel((5, 8), (1, 2, 3, 255))
        with self.assertRaisesRegex(ValueError, "off-palette.*#010203"):
            indexed_engine.write(_ctx(bad, palette=PALETTE))
        # and through the public export path (one stray pixel in a source frame)
        frames = self.tmp / "bad_frames"
        frames.mkdir(exist_ok=True)
        im = _cell(16, 20, RED, GOLD)
        im.putpixel((8, 8), (250, 0, 250, 255))
        im.save(frames / "hero_idle_0.png")
        with self.assertRaisesRegex(ValueError, "#fa00fa"):
            export_sprites(str(frames), str(self.tmp / "bad_out"), name="hero", formats=["indexed"], palette=PALETTE)

    def test_indexed_semi_transparent_pixel_raises(self) -> None:
        bad = self.atlas.copy()
        bad.putpixel((0, 0), (*RED, 128))
        with self.assertRaisesRegex(ValueError, "semi-transparent"):
            indexed_engine.write(_ctx(bad, palette=PALETTE))
        with self.assertRaisesRegex(ValueError, "semi-transparent"):
            indexed_engine.write(_ctx(bad, palette=None))

    def test_indexed_auto_palette(self) -> None:
        out = self.tmp / "auto"
        res = export_sprites(str(self.frames_dir), str(out), name="hero", formats=["indexed"])
        used = sorted({p[:3] for p in _pixels(self.atlas) if p[3] == 255})
        lines = (out / "hero.hex").read_text(encoding="ascii").splitlines()
        self.assertEqual(lines, ["{:02x}{:02x}{:02x}".format(*c) for c in used])
        self.assertEqual(res["indexed"]["colors"], len(used))
        with Image.open(out / "hero_indexed.png") as im:
            self.assertEqual(im.mode, "P")
            self.assertEqual(im.info.get("transparency"), 0)
            back = _pixels(im.convert("RGBA"))
        self.assertEqual(back, [(0, 0, 0, 0) if p[3] == 0 else p for p in _pixels(self.atlas)])
        res2 = export_sprites(str(self.frames_dir), str(self.tmp / "auto2"), name="hero", formats=["indexed"])
        self.assertEqual(Path(res["indexed"]["png"]).read_bytes(), Path(res2["indexed"]["png"]).read_bytes())

    def test_indexed_transparent_rgb_is_normalized(self) -> None:
        im = Image.new("RGBA", (3, 1), (0, 0, 0, 0))
        im.putpixel((0, 0), (9, 9, 9, 0))  # invisible junk colour must not need a palette slot
        im.putpixel((1, 0), (*RED, 255))
        palette, index = indexed_engine.build_palette(_ctx(im, palette=None))
        self.assertEqual(palette, [RED])
        self.assertEqual(index.tolist(), [[0, 1, 0]])

    def test_indexed_color_limits(self) -> None:
        many = Image.new("RGBA", (256, 1))
        for x in range(256):
            many.putpixel((x, 0), (x, 7, 7, 255))
        with self.assertRaisesRegex(ValueError, "at most 255"):
            indexed_engine.build_palette(_ctx(many, palette=None))
        full = Image.new("RGBA", (255, 1))
        for x in range(255):
            full.putpixel((x, 0), (x, 7, 7, 255))
        palette, index = indexed_engine.build_palette(_ctx(full, palette=None))
        self.assertEqual(len(palette), 255)
        self.assertEqual(int(index.max()), 255)
        big_pal = [(x, 7, 7) for x in range(256)]
        with self.assertRaisesRegex(ValueError, "at most 255"):
            indexed_engine.build_palette(_ctx(full, palette=big_pal))

    # ------------------------------------------------------------------ unity
    def test_unity_report(self) -> None:
        rep = self.res["unity"]
        self.assertNotIn("experimental", rep)  # the export report's `stability` is the marker
        self.assertEqual(rep["stability"], "experimental")
        self.assertEqual(rep["pixels_per_unit"], 32)
        self.assertEqual(rep["sprite_count"], len(FRAME_SPECS))
        self.assertEqual(rep["meta"], str(self.a_dir / "hero_atlas.png.meta"))
        import hashlib

        self.assertEqual(rep["guid"], hashlib.sha256(b"mode8:unity:guid:hero:hero_atlas.png").hexdigest()[:32])

    def test_unity_meta_structure(self) -> None:
        text = (self.a_dir / "hero_atlas.png.meta").read_text(encoding="utf-8")
        doc = _parse_unity_meta(text)
        top = doc["top"]
        self.assertTrue(text.startswith("fileFormatVersion: 2\n"))
        self.assertEqual(top["fileFormatVersion"], "2")
        self.assertRegex(top["guid"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(top["guid"], self.res["unity"]["guid"])
        self.assertTrue(top["TextureImporter"])
        self.assertEqual(top["textureType"], "8")
        self.assertEqual(top["spriteMode"], "2")
        self.assertEqual(top["filterMode"], "0")
        self.assertEqual(top["textureCompression"], "0")
        self.assertEqual(top["enableMipMap"], "0")
        self.assertEqual(top["alphaIsTransparency"], "1")
        self.assertEqual(top["spritePixelsToUnits"], "32")
        self.assertNotIn("\t", text)

        atlas_h = self.meta["meta"]["size"]["h"]
        pivot = self.res_pivot()
        sprites = doc["sprites"]
        self.assertEqual([s["name"] for s in sprites], list(self.meta["frames"]))
        for s in sprites:
            fr = self.meta["frames"][s["name"]]["frame"]
            self.assertEqual((s["x"], s["width"], s["height"]), (fr["x"], fr["w"], fr["h"]))
            self.assertEqual(s["y"], atlas_h - (fr["y"] + fr["h"]))
            self.assertEqual(s["alignment"], 9)
            self.assertAlmostEqual(s["pivot"][0], pivot[0] / fr["w"], places=5)
            self.assertAlmostEqual(s["pivot"][1], 1.0 - pivot[1] / fr["h"], places=5)
            self.assertTrue(-(2**63) <= s["internalID"] < 2**63 and s["internalID"] != 0)
            self.assertRegex(s["spriteID"], r"\A[0-9a-f]{32}\Z")
            self.assertEqual(s["internalID"], unity_engine.internal_id_for("hero", s["name"]))
        ids = {s["name"]: s["internalID"] for s in sprites}
        self.assertEqual(len(set(ids.values())), len(ids))
        self.assertEqual(doc["id_table"], ids)
        self.assertEqual(doc["name_table"], ids)

        other = _parse_unity_meta((self.b_dir / "hero_atlas.png.meta").read_text(encoding="utf-8"))
        self.assertEqual({s["name"]: s["internalID"] for s in other["sprites"]}, ids)
        self.assertEqual(other["top"]["guid"], top["guid"])

    def res_pivot(self) -> tuple[int, int]:
        src = (self.a_dir / "hero.lua").read_text(encoding="utf-8")
        m = re.search(r"pivot = \{ x = (-?\d+), y = (-?\d+) \}", src)
        return int(m.group(1)), int(m.group(2))

    def test_unity_default_ppu_and_quoted_names(self) -> None:
        frame = _cell(8, 8, RED, GOLD)
        names = ["yes", "a b: c", "1st"]
        meta = {"frames": {n: {"frame": {"x": i * 9 + 1, "y": 1, "w": 8, "h": 8}} for i, n in enumerate(names)},
                "meta": {"size": {"w": 28, "h": 10}}}
        out = self.tmp / "unity_q"
        out.mkdir(exist_ok=True)
        ctx = ExportContext(name="q", out_dir=str(out), frames={n: frame for n in names}, atlas=frame,
                            atlas_png=str(out / "q_atlas.png"), meta=meta, animations={}, fps=8,
                            palette=None, pivot=[4, 8], options={})
        rep = unity_engine.write(ctx)
        self.assertEqual(rep["pixels_per_unit"], 16)
        text = Path(rep["meta"]).read_text(encoding="utf-8")
        self.assertIn("  spritePixelsToUnits: 16\n", text)
        for n in names:
            self.assertIn(f"      name: {json.dumps(n)}\n", text)
        self.assertIn("        y: 1\n", text)  # 10 - (1 + 8)
        self.assertIn("      pivot: {x: 0.5, y: 0}\n", text)
        with self.assertRaises(ValueError):
            unity_engine.write(ExportContext(**{**ctx.__dict__, "options": {"pixels_per_unit": 0}}))


def _yaml_double_quoted(token: str) -> str:
    """Decode a YAML double-quoted scalar (the escapes `unity.yaml_scalar` emits) -- a stdlib-only
    stand-in for PyYAML so the round-trip check always runs."""
    assert token.startswith('"') and token.endswith('"'), token
    body, out, i = token[1:-1], [], 0
    named = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
             "e": "\x1b", '"': '"', "\\": "\\", "N": "\x85", "L": " ", "P": " "}
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            assert ch != '"', token
            out.append(ch)
            i += 1
            continue
        esc = body[i + 1]
        width = {"x": 2, "u": 4, "U": 8}.get(esc)
        if width:
            code = int(body[i + 2:i + 2 + width], 16)
            out.append(chr(code))
            i += 2 + width
        else:
            out.append(named[esc])
            i += 2
    return "".join(out)


class UnityReviewRegressionTests(unittest.TestCase):
    """Regressions for the v0.9 library review: ppu validation, YAML escapes, guid namespaces,
    mixed frame sizes."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mode8-unity-rr-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _ctx(self, names, sizes=None, pivot=(4, 8), **options) -> ExportContext:
        sizes = sizes or {n: (8, 8) for n in names}
        frames, meta_frames, x = {}, {}, 1
        for n in names:
            w, h = sizes[n]
            frames[n] = _cell(w, h, RED, GOLD)
            meta_frames[n] = {"frame": {"x": x, "y": 1, "w": w, "h": h}}
            x += w + 1
        atlas_h = max(h for _w, h in sizes.values()) + 2
        atlas = Image.new("RGBA", (x, atlas_h), (0, 0, 0, 0))
        return ExportContext(
            name="hero", out_dir=str(self.tmp), frames=frames, atlas=atlas,
            atlas_png=str(self.tmp / "hero_atlas.png"),
            meta={"frames": meta_frames, "meta": {"size": {"w": x, "h": atlas_h}}}, animations={}, fps=8,
            palette=None, pivot=list(pivot) if pivot is not None else None, options=options,
        )

    def test_validate_pixels_per_unit(self) -> None:
        self.assertEqual(unity_engine.MAX_PIXELS_PER_UNIT, 4096)
        for ok in (1, 16, 100, 4096):
            self.assertEqual(unity_engine.validate_pixels_per_unit(ok), ok)
        for bad in (0, -1, 4097, 10**9, True, False, 16.0, 1.5, "16", None, [16]):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                unity_engine.validate_pixels_per_unit(bad)
        self.assertIn("validate_pixels_per_unit", unity_engine.__all__)
        self.assertIn("MAX_PIXELS_PER_UNIT", unity_engine.__all__)

    def test_render_rejects_bad_ppu(self) -> None:
        for bad in (0, 4097, True, "32", 2.5):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                unity_engine.render(self._ctx(["a"], pixels_per_unit=bad))
            with self.assertRaises(ValueError):
                unity_engine.validate(self._ctx(["a"], pixels_per_unit=bad))

    def test_non_bmp_and_control_names_are_valid_yaml(self) -> None:
        names = ["\U0001F600", "hero_\U0001F525_0", "é_3", "nl\nline", "tab\tx", "\x00z", "del\x7f",
                 "c1\x85x", "ls x", "q\"b", "back\\slash", "yes", "- list", "日本"]
        text, _guid, _ppu, sprites = unity_engine.render(self._ctx(names))
        self.assertNotRegex(text, r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")  # no UTF-16 surrogate escapes
        text.encode("utf-8")  # strictly encodable
        self.assertIn('      name: "\U0001F600"\n', text)  # printable non-BMP kept verbatim
        tokens = re.findall(r"^      name: (.+)$", text, re.M)
        decoded = [_yaml_double_quoted(t) if t.startswith('"') else t for t in tokens]
        self.assertEqual(decoded, names)
        for line in text.splitlines():  # every scalar stays on its own line
            self.assertFalse(any(c in line for c in "\x85  \x00\x7f"), repr(line))
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError:
            return
        doc = yaml.safe_load(text)["TextureImporter"]
        self.assertEqual([s["name"] for s in doc["spriteSheet"]["sprites"]], names)
        self.assertEqual(list(doc["spriteSheet"]["nameFileIdTable"]), names)
        self.assertEqual([e["second"] for e in doc["internalIDToNameTable"]], names)

    def test_guid_namespace(self) -> None:
        import hashlib

        base = unity_engine.render(self._ctx(["a", "b"]))
        same = unity_engine.render(self._ctx(["a", "b"], guid_namespace=None))
        empty = unity_engine.render(self._ctx(["a", "b"], guid_namespace=""))
        # Default ids are unchanged (no namespace == the pre-namespace hashes).
        self.assertEqual(base[1], hashlib.sha256(b"mode8:unity:guid:hero:hero_atlas.png").hexdigest()[:32])
        self.assertEqual(base[0], same[0])
        self.assertEqual(base[0], empty[0])
        p1 = unity_engine.render(self._ctx(["a", "b"], guid_namespace="project_one"))
        p1b = unity_engine.render(self._ctx(["a", "b"], guid_namespace="project_one"))
        p2 = unity_engine.render(self._ctx(["a", "b"], guid_namespace="project_two"))
        self.assertEqual(p1[0], p1b[0])  # deterministic
        guids = {base[1], p1[1], p2[1]}
        self.assertEqual(len(guids), 3)
        ids = [{s["internal_id"] for s in r[3]} | {s["sprite_id"] for s in r[3]} for r in (base, p1, p2)]
        self.assertFalse(ids[0] & ids[1] or ids[0] & ids[2] or ids[1] & ids[2])
        # A namespace/name boundary shift cannot forge a collision.
        self.assertNotEqual(unity_engine.guid_for("b:c", "x.png", "a"), unity_engine.guid_for("c", "x.png", "a:b"))
        for bad in (1, ["p"], b"p"):
            with self.subTest(ns=bad), self.assertRaises(ValueError):
                unity_engine.validate(self._ctx(["a"], guid_namespace=bad))

    def test_guid_namespace_through_export(self) -> None:
        frames = self.tmp / "frames"
        frames.mkdir()
        _cell(16, 20, RED, GOLD).save(frames / "hero_idle.png")
        a = export_sprites(str(frames), str(self.tmp / "a"), name="hero", formats=["unity"],
                           engine_options={"guid_namespace": "game_a"})
        b = export_sprites(str(frames), str(self.tmp / "b"), name="hero", formats=["unity"],
                           engine_options={"guid_namespace": "game_b"})
        self.assertNotEqual(a["unity"]["guid"], b["unity"]["guid"])
        out = self.tmp / "bad"
        with self.assertRaises(ValueError):
            export_sprites(str(frames), str(out), name="hero", formats=["atlas", "unity"],
                           engine_options={"guid_namespace": 7})
        self.assertFalse(out.exists())

    def test_mixed_frame_sizes_keep_pivots_inside_each_sprite(self) -> None:
        sizes = {"jump": (24, 32), "walk_0": (16, 16), "walk_1": (16, 16)}
        ctx = self._ctx(list(sizes), sizes=sizes, pivot=(12, 31))
        _text, _g, _p, sprites = unity_engine.render(ctx)
        piv = {s["name"]: (s["pivot_x"], s["pivot_y"]) for s in sprites}
        for n, (px, py) in piv.items():
            self.assertTrue(0 <= px <= 1 and 0 <= py <= 1, (n, px, py))
        self.assertAlmostEqual(piv["jump"][0], 12 / 24)
        self.assertAlmostEqual(piv["jump"][1], 1 - 31 / 32)
        self.assertEqual(piv["walk_0"], (12 / 16, 0.0))  # y clamped to the frame's bottom edge
        self.assertEqual(unity_engine.write(ctx)["pivot_clamped"], ["walk_0", "walk_1"])
        # No pivot on the context: each frame's own bottom-centre.
        _t, _g, _p, sprites = unity_engine.render(self._ctx(list(sizes), sizes=sizes, pivot=None))
        self.assertEqual({(s["pivot_x"], s["pivot_y"]) for s in sprites}, {(0.5, 0.0)})


if __name__ == "__main__":
    unittest.main()
