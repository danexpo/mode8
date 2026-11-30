"""Tests for mode8.font.export_font: AngelCode BMFont text `.fnt` + atlas `.png` + `.json` export.

The optional live check imports the exported `.fnt` into a throwaway Godot 4 project headlessly and verifies it
loads as a `FontFile` with every printable ASCII glyph (skipped when no `godot` binary is installed).
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mode8 import font  # noqa: E402
from mode8.font import (  # noqa: E402
    ACCENT_H, ADVANCE, CAP_HEIGHT, DESCENT, FONT_EXPORT_FORMATS, GLYPH_H, GLYPH_W, GLYPHS_ABOVE, KERNING, LEADING,
    LINE_HEIGHT, export_font, glyph_advance, render_text,
)

# Round 2 (BC-T4d): the default charset is printable ASCII + the Latin-1 supplement (191 glyphs).
CODES = list(range(32, 127)) + list(range(160, 256))


def _above(code: int) -> int:
    """Rows (scale 1) a glyph's rect reaches above the caps: ACCENT_H for an accent over a capital, else 0."""
    return ACCENT_H if chr(code) in GLYPHS_ABOVE else 0


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _rgba(path: str) -> np.ndarray:
    with Image.open(path) as im:
        im.load()
        return np.asarray(im.convert("RGBA")).copy()


def _parse_fnt(path: str) -> dict:
    """Strict AngelCode BMFont text parser: every line is `<tag> key=value ...` with no stray tokens."""
    with open(path, encoding="utf-8") as fh:
        raw = fh.read()
    assert raw.endswith("\n") and "\r" not in raw, "fnt must use LF line endings"
    out: dict = {"info": None, "common": None, "page": [], "chars": None, "char": [], "kernings": None, "kerning": []}
    for line in raw.splitlines():
        tokens = shlex.split(line, posix=True)
        tag, pairs = tokens[0], tokens[1:]
        kv: dict = {}
        for p in pairs:
            assert "=" in p, f"stray token {p!r} in {line!r}"
            k, v = p.split("=", 1)
            assert k not in kv, f"duplicate key {k!r}"
            kv[k] = v
        if tag in ("info", "common", "chars", "kernings"):
            assert out[tag] is None, f"duplicate {tag} line"
            out[tag] = kv
        elif tag in ("page", "char", "kerning"):
            out[tag].append(kv)
        else:
            raise AssertionError(f"unexpected line tag {tag!r}")
    out["raw"] = raw
    return out


def _dilate8(mask: np.ndarray) -> np.ndarray:
    p = np.pad(mask, 1)
    h, w = mask.shape
    out = np.zeros_like(mask)
    for dy in range(3):
        for dx in range(3):
            out |= p[dy:dy + h, dx:dx + w]
    return out


def _expected_cell(code: int, color, outline, shadow, scale: int) -> tuple[np.ndarray, tuple[int, int]]:
    """Independently rebuild the expected cell from render_text, on a margin-padded canvas (to detect clipping)."""
    # BC18: proportional by default, so a glyph's rect is as wide as its own ink (render_text of one char).
    ink = np.asarray(render_text(chr(code), color=(255, 255, 255), scale=1))[..., 3] == 255
    ink_h, ink_w = ink.shape  # GLYPH_H, + ACCENT_H for an accent over a capital
    m = 3
    fg = np.pad(ink, m)
    ol = (_dilate8(fg) & ~fg) if outline is not None else np.zeros_like(fg)
    body = fg | ol
    sh = np.zeros_like(fg)
    if shadow is not None:
        sh[1:, 1:] = body[:-1, :-1]
        sh &= ~body
    arr = np.zeros(fg.shape + (4,), dtype=np.uint8)
    if shadow is not None:
        arr[sh] = (*shadow, 255)
    if outline is not None:
        arr[ol] = (*outline, 255)
    arr[fg] = (*color, 255)
    ext_l = 1 if outline is not None else 0
    ext_t = ext_l
    ext_r = ext_l + (1 if shadow is not None else 0)
    ext_b = ext_r
    arr = np.repeat(np.repeat(arr, scale, axis=0), scale, axis=1)
    return arr, ((m - ext_l) * scale, (m - ext_t) * scale, (m + ink_w + ext_r) * scale,
                 (m + ink_h + ext_b) * scale)


def _rects_overlap(a: dict, b: dict) -> bool:
    return not (a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"] or
                a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"])


class ExportFontTests(unittest.TestCase):
    def test_defaults_write_three_files_deterministically(self):
        digests = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as td:
                r = export_font(td)
                self.assertEqual(r["name"], "font")
                self.assertEqual(r["out_dir"], td)
                self.assertEqual(sorted(os.listdir(td)), ["font.fnt", "font.png", "font_font.json"])
                self.assertEqual(r["files"], [r["png"], r["fnt"], r["json"]])
                self.assertEqual(r["png"], os.path.join(td, "font.png"))
                self.assertEqual(r["glyph_count"], 191)
                self.assertEqual(r["scale"], 1)
                self.assertEqual(r["line_height"], LINE_HEIGHT)
                with Image.open(r["png"]) as im:
                    self.assertEqual(im.mode, "RGBA")
                    self.assertEqual(list(im.size), r["atlas_size"])
                digests.append(tuple(_sha(p) for p in r["files"]))
        self.assertEqual(digests[0], digests[1])

    def test_fnt_strict_structure_and_rects(self):
        for kw in ({}, {"scale": 3}, {"outline": "#000000", "shadow": "#202030", "scale": 2}):
            with self.subTest(**kw), tempfile.TemporaryDirectory() as td:
                r = export_font(td, name="pix", **kw)
                f = _parse_fnt(r["fnt"])
                s = kw.get("scale", 1)
                aw, ah = r["atlas_size"]
                info, common = f["info"], f["common"]
                self.assertTrue(f["raw"].startswith('info face="pix" '))
                self.assertEqual(info["face"], "pix")
                self.assertEqual(int(info["size"]), GLYPH_H * s)
                # BC18 tight metrics: lineHeight / base are the plain font's whatever the effects.
                self.assertEqual(int(common["lineHeight"]), LINE_HEIGHT * s)
                self.assertEqual(int(common["base"]), (LEADING + CAP_HEIGHT) * s)
                self.assertEqual(r["size"], GLYPH_H * s)
                self.assertEqual(info["unicode"], "1")
                self.assertEqual(info["smooth"], "0")
                for k in ("lineHeight", "base", "scaleW", "scaleH", "pages", "packed"):
                    self.assertRegex(common[k], r"^\d+$", k)
                self.assertEqual(int(common["lineHeight"]), r["line_height"])
                self.assertEqual((int(common["scaleW"]), int(common["scaleH"])), (aw, ah))
                self.assertEqual(common["pages"], "1")
                self.assertEqual(common["packed"], "0")
                self.assertLessEqual(int(common["base"]), int(common["lineHeight"]))
                self.assertEqual(f["page"], [{"id": "0", "file": "pix.png"}])
                self.assertIn('page id=0 file="pix.png"\n', f["raw"])
                self.assertEqual(f["chars"], {"count": "191"})
                self.assertEqual(len(f["char"]), 191)
                keys = ["id", "x", "y", "width", "height", "xoffset", "yoffset", "xadvance", "page", "chnl"]
                rects = []
                for c in f["char"]:
                    self.assertEqual(list(c), keys)
                    self.assertEqual(c["page"], "0")
                    self.assertEqual(c["chnl"], "15")
                    rc = {k: int(v) for k, v in c.items()}
                    self.assertGreater(rc["width"], 0)
                    self.assertGreater(rc["height"], 0)
                    self.assertGreaterEqual(rc["x"], 0)
                    self.assertGreaterEqual(rc["y"], 0)
                    self.assertLessEqual(rc["x"] + rc["width"], aw)
                    self.assertLessEqual(rc["y"] + rc["height"], ah)
                    # Proportional advance (BC18): the glyph's ink width + 1 px; effects overhang through
                    # xoffset (-1 px with an outline) and the next glyph's 1 px ink gap.
                    ext_l = s if "outline" in kw else 0
                    ext_r = ext_l + (s if "shadow" in kw else 0)
                    ink_w = rc["width"] - ext_l - ext_r
                    self.assertEqual(rc["xadvance"], glyph_advance(chr(rc["id"])) * s)
                    self.assertGreaterEqual(rc["xadvance"], ink_w + s)  # keeps a letter gap
                    self.assertEqual(rc["xoffset"], -ext_l)
                    # An accent over a capital makes the rect ACCENT_H taller, starting that much higher.
                    above = _above(rc["id"]) * s
                    self.assertEqual(rc["yoffset"], LEADING * s - ext_l - above)
                    self.assertEqual(rc["height"], GLYPH_H * s + above + ext_l + ext_r)
                    rects.append(rc)
                self.assertEqual([rc["id"] for rc in rects], CODES)
                # BMFont kerning block: `kernings count=N` then N `kerning first= second= amount=` lines,
                # the kerning table at scale s, between exported characters only.
                expect_kern = sorted((ord(a), ord(b), k * s) for (a, b), k in KERNING.items())
                self.assertGreater(len(expect_kern), 0)
                self.assertEqual(f["kernings"], {"count": str(len(expect_kern))})
                self.assertEqual(r["kerning_pairs"], len(expect_kern))
                for kl in f["kerning"]:
                    self.assertEqual(list(kl), ["first", "second", "amount"])
                self.assertEqual([tuple(int(kl[k]) for k in ("first", "second", "amount")) for kl in f["kerning"]],
                                 expect_kern)
                self.assertTrue(f["raw"].index("kernings count=") > f["raw"].rindex("char id="))
                for i in range(len(rects)):
                    for j in range(i + 1, len(rects)):
                        self.assertFalse(_rects_overlap(rects[i], rects[j]), (rects[i]["id"], rects[j]["id"]))
                # 1px transparent gutter: everything outside the rects is fully transparent.
                atlas = _rgba(r["png"])
                covered = np.zeros((ah, aw), dtype=bool)
                for rc in rects:
                    covered[rc["y"]:rc["y"] + rc["height"], rc["x"]:rc["x"] + rc["width"]] = True
                    # no two rects touch: the pixel ring around each rect is outside every rect
                    self.assertGreaterEqual(rc["x"], 1)
                    self.assertGreaterEqual(rc["y"], 1)
                    self.assertLessEqual(rc["x"] + rc["width"], aw - 1)
                    self.assertLessEqual(rc["y"] + rc["height"], ah - 1)
                self.assertFalse(atlas[~covered][:, 3].any())
                grown = np.zeros_like(covered)
                for rc in rects:
                    grown[rc["y"] - 1:rc["y"] + rc["height"] + 1, rc["x"] - 1:rc["x"] + rc["width"] + 1] = True
                    inner = np.zeros_like(covered)
                    inner[rc["y"]:rc["y"] + rc["height"], rc["x"]:rc["x"] + rc["width"]] = True
                    ring = grown & ~inner
                    self.assertFalse((ring & covered).any(), rc["id"])
                    grown[:] = False

    def test_glyphs_match_render_text_pixel_for_pixel(self):
        for color, scale in (((255, 255, 255), 1), ((200, 40, 90), 1), ((10, 220, 130), 2), ((255, 255, 255), 4)):
            with self.subTest(color=color, scale=scale), tempfile.TemporaryDirectory() as td:
                r = export_font(td, color="#%02x%02x%02x" % color if scale == 2 else color, scale=scale)
                atlas = _rgba(r["png"])
                f = _parse_fnt(r["fnt"])
                for c in f["char"]:
                    code, x, y, w, h = (int(c[k]) for k in ("id", "x", "y", "width", "height"))
                    crop = atlas[y:y + h, x:x + w]
                    ref = np.asarray(render_text(chr(code), color=color, scale=scale))
                    self.assertEqual(crop.shape, ref.shape, chr(code))
                    self.assertTrue(np.array_equal(crop, ref), f"glyph {code} {chr(code)!r} differs")
                    # BC18: proportional advance; the 2 px leading sits above the ink (yoffset); an accent over a
                    # capital uses that leading (round 2), so its rect starts ACCENT_H higher.
                    self.assertEqual(int(c["xadvance"]), glyph_advance(chr(code)) * scale)
                    self.assertEqual((int(c["xoffset"]), int(c["yoffset"])),
                                     (0, (LEADING - _above(code)) * scale))
        # mono=True: every glyph is the full 5 px cell and advances by ADVANCE.
        with tempfile.TemporaryDirectory() as td:
            r = export_font(td, mono=True, scale=2)
            self.assertTrue(r["mono"])
            atlas = _rgba(r["png"])
            for c in _parse_fnt(r["fnt"])["char"]:
                code, x, y, w, h = (int(c[k]) for k in ("id", "x", "y", "width", "height"))
                self.assertEqual((w, int(c["xadvance"])), (GLYPH_W * 2, ADVANCE * 2), chr(code))
                ref = np.asarray(render_text(chr(code), color=(255, 255, 255), scale=2, mono=True))
                self.assertTrue(np.array_equal(atlas[y:y + h, x:x + w], ref), chr(code))

    def test_effects_binary_alpha_colors_and_no_clipping(self):
        white = (255, 255, 255)
        black = (0, 0, 0)
        dusk = (0x20, 0x20, 0x30)
        cases = [
            ({"scale": 2}, None, None, 2),
            ({"outline": "#000000"}, black, None, 1),
            ({"shadow": "#202030"}, None, dusk, 1),
            ({"outline": "#000000", "shadow": "#202030"}, black, dusk, 1),
            ({"outline": (0, 0, 0), "shadow": "#202030", "scale": 3}, black, dusk, 3),
        ]
        for kw, ol, sh, scale in cases:
            with self.subTest(**kw), tempfile.TemporaryDirectory() as td:
                r = export_font(td, **kw)
                atlas = _rgba(r["png"])
                self.assertTrue(set(np.unique(atlas[..., 3]).tolist()) <= {0, 255})
                self.assertFalse(atlas[atlas[..., 3] == 0][:, :3].any(), "transparent pixels must be (0,0,0,0)")
                colors = {tuple(p) for p in atlas[atlas[..., 3] == 255][:, :3].tolist()}
                expect = {white} | ({ol} if ol else set()) | ({sh} if sh else set())
                self.assertEqual(colors, expect)
                f = _parse_fnt(r["fnt"])
                for c in f["char"]:
                    code, x, y, w, h = (int(c[k]) for k in ("id", "x", "y", "width", "height"))
                    full, (x0, y0, x1, y1) = _expected_cell(code, white, ol, sh, scale)
                    self.assertEqual((x1 - x0, y1 - y0), (w, h))
                    outside = full[..., 3].copy()
                    outside[y0:y1, x0:x1] = 0
                    self.assertFalse(outside.any(), f"effect clipped for {chr(code)!r}")
                    self.assertTrue(np.array_equal(atlas[y:y + h, x:x + w], full[y0:y1, x0:x1]), chr(code))
                    if ol is not None or sh is not None:
                        # foreground is never overwritten by effects
                        cell = atlas[y:y + h, x:x + w]
                        ext = scale if ol is not None else 0
                        ink = np.asarray(render_text(chr(code), color=white, scale=scale))
                        win = cell[ext:ext + ink.shape[0], ext:ext + ink.shape[1]]
                        self.assertTrue(np.array_equal(win[ink[..., 3] == 255], ink[ink[..., 3] == 255]))
                self.assertEqual(r["scale"], scale)

    def test_json_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            r = export_font(td, name="hud", color="#ffcc00", outline="#000000", shadow="#202030", scale=2)
            with open(r["json"], encoding="utf-8") as fh:
                meta = json.load(fh)
            f = _parse_fnt(r["fnt"])
        self.assertEqual(meta["name"], "hud")
        self.assertEqual(meta["image"], "hud.png")
        self.assertEqual(meta["scale"], 2)
        self.assertEqual((meta["glyph_w"], meta["glyph_h"]), (GLYPH_W * 2, GLYPH_H * 2))
        # BC18: tight metrics and the mono flag; round 2 (format_version 3): Latin-1 charset and kerning.
        self.assertEqual(meta["format_version"], 3)
        self.assertEqual((meta["charset"], meta["accent_h"], meta["glyph_count"]), ("latin1", ACCENT_H * 2, 191))
        self.assertEqual(meta["kernings"], [[int(k[x]) for x in ("first", "second", "amount")] for k in f["kerning"]])
        self.assertEqual(len(meta["kernings"]), len(KERNING))
        self.assertFalse(meta["mono"])
        self.assertEqual((meta["size"], meta["cap_height"], meta["descent"]),
                         (GLYPH_H * 2, CAP_HEIGHT * 2, DESCENT * 2))
        self.assertEqual(meta["base"], (LEADING + CAP_HEIGHT) * 2)
        self.assertEqual(meta["advance"], ADVANCE * 2)  # the mono advance (an upper bound)
        self.assertEqual(meta["line_height"], r["line_height"])
        self.assertEqual(meta["atlas_size"], r["atlas_size"])
        self.assertEqual((meta["color"], meta["outline"], meta["shadow"]), ("#ffcc00", "#000000", "#202030"))
        self.assertEqual(len(meta["chars"]), 191)
        for jc, fc in zip(meta["chars"], f["char"]):
            self.assertEqual(set(jc), {"code", "char", "x", "y", "width", "height", "xoffset", "yoffset", "xadvance"})
            self.assertEqual(jc["char"], chr(jc["code"]))
            for k_json, k_fnt in (("code", "id"), ("x", "x"), ("y", "y"), ("width", "width"), ("height", "height"),
                                  ("xoffset", "xoffset"), ("yoffset", "yoffset"), ("xadvance", "xadvance")):
                self.assertEqual(jc[k_json], int(fc[k_fnt]))
            self.assertEqual(jc["xadvance"], glyph_advance(jc["char"]) * 2)
            self.assertLessEqual(jc["xadvance"], meta["advance"])

    def test_formats_subset(self):
        with tempfile.TemporaryDirectory() as td:
            r = export_font(td, name="only", formats=["json"])
            self.assertEqual(os.listdir(td), ["only_font.json"])
            self.assertIsNone(r["png"])
            self.assertIsNone(r["fnt"])
            self.assertEqual(r["files"], [r["json"]])
        with tempfile.TemporaryDirectory() as td:
            r = export_font(td, name="f", formats=("fnt",))
            self.assertEqual(sorted(os.listdir(td)), ["f.fnt", "f.png"])  # .fnt always ships its atlas page
            self.assertIsNone(r["json"])
        with tempfile.TemporaryDirectory() as td:
            export_font(td, name="p", formats=["png"])
            self.assertEqual(os.listdir(td), ["p.png"])
        self.assertEqual(FONT_EXPORT_FORMATS, ("png", "fnt", "json"))

    def test_invalid_arguments_raise_value_error(self):
        bad = [
            {"scale": 0}, {"scale": -1}, {"scale": 17}, {"scale": 1.5}, {"scale": True}, {"scale": "2"},
            {"formats": ["png", "bmp"]}, {"formats": []}, {"formats": "png"},
            {"color": "#gggggg"}, {"color": "#12345"}, {"color": "red"}, {"outline": "#xyz"},
            {"shadow": "#1234567"}, {"color": (256, 0, 0)}, {"color": (1, 2)}, {"outline": (0.5, 0, 0)},
            {"name": ""}, {"name": "../x"}, {"name": "a/b"}, {"name": "a b"}, {"name": 'q"'},
        ]
        for kw in bad:
            with self.subTest(**{k: repr(v) for k, v in kw.items()}), tempfile.TemporaryDirectory() as td:
                with self.assertRaises(ValueError):
                    export_font(td, **kw)
                self.assertEqual(os.listdir(td), [], "nothing is written on invalid input")

    def test_existing_font_api_untouched(self):
        # BC18: 5x9 cell (7 px caps + 2 px descender), 11 px line; proportional by default.
        self.assertEqual((font.GLYPH_W, font.GLYPH_H, font.ADVANCE, font.LINE_HEIGHT), (5, 9, 6, 11))
        for n in ("text_width", "render_text", "draw_text", "text_mask", "text_height", "line_width",
                  "export_font", "FONT_EXPORT_FORMATS"):
            self.assertIn(n, font.__all__)
        self.assertEqual(font.text_width("Hi"), 7)
        self.assertEqual(font.text_width("Hi", mono=True), 11)


def _godot_bin() -> str | None:
    found = shutil.which("godot") or shutil.which("godot4")
    if found:
        return found
    return "/usr/bin/godot" if os.path.isfile("/usr/bin/godot") else None


_CHECK_GD = """extends SceneTree
func _check(path: String, tag: String) -> void:
\tvar f = load(path)
\tif f == null:
\t\tprint("CHECK %s_class=null" % tag)
\t\treturn
\tprint("CHECK %s_class=%s" % [tag, f.get_class()])
\tvar missing := 0
\tfor c in range(32, 127):
\t\tif not f.has_char(c):
\t\t\tmissing += 1
\tprint("CHECK %s_missing=%d" % [tag, missing])
\tvar missing_latin1 := 0
\tfor c in range(160, 256):
\t\tif not f.has_char(c):
\t\t\tmissing_latin1 += 1
\tprint("CHECK %s_missing_latin1=%d" % [tag, missing_latin1])
\tprint("CHECK %s_kern_To=%d" % [tag, int(f.get_kerning(0, f.fixed_size, Vector2i(84, 111)).x)])
\tprint("CHECK %s_height=%d" % [tag, int(f.get_height(f.fixed_size))])
\tprint("CHECK %s_ascent=%d" % [tag, int(f.get_ascent(f.fixed_size))])
\tprint("CHECK %s_aa=%d" % [tag, f.antialiasing])
\tvar sz := Vector2i(f.fixed_size, 0)
\tprint("CHECK %s_advance=%d" % [tag, int(f.get_glyph_advance(0, f.fixed_size, 65).x)])
\tvar r: Rect2 = f.get_glyph_uv_rect(0, sz, 65)
\tprint("CHECK %s_uvA=%d,%d,%d,%d" % [tag, int(r.position.x), int(r.position.y), int(r.size.x), int(r.size.y)])
\tvar img: Image = f.get_texture_image(0, sz, 0)
\timg.convert(Image.FORMAT_RGBA8)
\timg.save_png(ProjectSettings.globalize_path("res://_%s_godot.png" % tag))
\tprint("CHECK %s_tex=%dx%d" % [tag, img.get_width(), img.get_height()])

func _initialize():
\t_check("res://fonts/font.fnt", "plain")
\t_check("res://fonts/fx.fnt", "fx")
\tquit(0)
"""


@unittest.skipUnless(_godot_bin(), "Godot 4 binary not installed")
class GodotHeadlessFontTests(unittest.TestCase):
    def test_fnt_imports_as_fontfile_with_all_ascii(self):
        godot = _godot_bin()
        with tempfile.TemporaryDirectory() as proj:
            fonts = os.path.join(proj, "fonts")
            plain = export_font(fonts, name="font", formats=["png", "fnt"])
            fx = export_font(fonts, name="fx", color="#ffcc00", outline="#000000", shadow="#202030", scale=2,
                             formats=["png", "fnt"])
            with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:
                fh.write('config_version=5\n\n[application]\nconfig/name="font_probe"\n')
            with open(os.path.join(proj, "check.gd"), "w", encoding="utf-8") as fh:
                fh.write(_CHECK_GD)
            env = dict(os.environ, HOME=proj, XDG_DATA_HOME=os.path.join(proj, ".data"),
                       XDG_CONFIG_HOME=os.path.join(proj, ".config"), XDG_CACHE_HOME=os.path.join(proj, ".cache"))
            outs = []
            for args in (["--import"], ["--script", "res://check.gd"]):
                p = subprocess.run([godot, "--headless", "--path", proj, *args], capture_output=True, text=True,
                                   env=env, timeout=180)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                outs.append(p.stdout + p.stderr)
            imported = os.listdir(os.path.join(proj, ".godot", "imported"))
            self.assertTrue(any(n.startswith("font.fnt-") and n.endswith(".fontdata") for n in imported), imported)
            tex = {tag: _rgba(os.path.join(proj, f"_{tag}_godot.png")) for tag in ("plain", "fx")}
            src = {"plain": _rgba(plain["png"]), "fx": _rgba(fx["png"])}
        # Known Godot 4 headless quirk (v1 fonts too): importing several BMFont files in one --import pass
        # sometimes logs `Parameter "t" is null` from the dummy renderer's texture storage. Tolerated in the
        # import pass only; the load pass must be spotless.
        imp = [ln for ln in outs[0].splitlines()
               if 'Parameter "t" is null' not in ln and "dummy/storage/texture_storage.h" not in ln]
        log = "\n".join(imp) + "\n" + outs[1]
        for marker in ("ERROR", "Parse Error", "SCRIPT ERROR", "Failed loading", "Cannot open"):
            self.assertNotIn(marker, log, log)
        checks = dict(line[6:].split("=", 1) for line in log.splitlines() if line.startswith("CHECK "))
        for tag, r in (("plain", plain), ("fx", fx)):
            self.assertEqual(checks.get(f"{tag}_class"), "FontFile", log)
            self.assertEqual(checks.get(f"{tag}_missing"), "0", log)  # has_char() true for every code 32..126
            self.assertEqual(checks.get(f"{tag}_missing_latin1"), "0", log)  # and for the Latin-1 block 160..255
            # the BMFont `kerning` lines reach Godot: "To" is tightened by the table's amount (x scale)
            self.assertEqual(int(checks[f"{tag}_kern_To"]), font.kerning("T", "o") * r["scale"], log)
            self.assertEqual(int(checks[f"{tag}_height"]), r["line_height"])
            self.assertEqual(checks.get(f"{tag}_aa"), "0", log)  # smooth=0 -> no antialiasing (crisp pixels)
            self.assertEqual(checks.get(f"{tag}_tex"), "%dx%d" % tuple(r["atlas_size"]))
            # Godot keeps the pre-colored RGBA atlas pixel-for-pixel (colors, outline and shadow intact).
            self.assertTrue(np.array_equal(tex[tag], src[tag]), tag)
        # BC18 tight metrics: ascent = base (2 px leading + 7 px caps) and the glyph's own advance, with or
        # without effects (an outline overhangs through xoffset instead of widening the advance).
        self.assertEqual(int(checks["plain_ascent"]), LEADING + CAP_HEIGHT)
        self.assertEqual(int(checks["plain_advance"]), glyph_advance("A"))
        self.assertEqual(int(checks["fx_advance"]), glyph_advance("A") * 2)
        self.assertEqual(int(checks["fx_ascent"]), (LEADING + CAP_HEIGHT) * 2)
        # 'A' (code 65) is cell #33: column 1, row 2 of the 16-column grid with a 1px gutter; the cells are
        # ACCENT_H taller since the Latin-1 capitals carry accents (round 2), 'A' itself stays 5x9.
        self.assertEqual(checks["plain_uvA"], "%d,%d,%d,%d" % (1 + 1 * (GLYPH_W + 1), 1 + 2 * (GLYPH_H + ACCENT_H + 1),
                                                               GLYPH_W, GLYPH_H))


if __name__ == "__main__":
    unittest.main()
