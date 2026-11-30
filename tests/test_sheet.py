"""Tests for the built-in 5x9 pixel font (BC18) and the auto-wrapping contact sheet renderer."""
from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mode8 import font  # noqa: E402
from mode8.font import ADVANCE, GLYPH_H, GLYPH_W, GLYPHS, LINE_HEIGHT, draw_text, render_text, text_width  # noqa: E402
from mode8.sheet import ellipsize_middle, render_contact_sheet, shared_prefix, wrap_label  # noqa: E402

RANGER_FRAMES = [
    "idle_0", "idle_1", "idle_2", "idle_3",
    "walk_0", "walk_1", "walk_2", "walk_3", "walk_4", "walk_5",
    "attack_windup", "attack_strike", "attack_recover",
    "hurt", "death_0", "death_1", "death_2",
    "jump_takeoff_very_long_frame_name_that_needs_wrapping_and_more", "fall",
]
FX_KINDS_11 = ["hitflash", "dissolve", "spawn", "shatter", "afterimage", "outline_pulse",
               "impact", "slash_arc", "explosion", "smoke_puff", "sparkle"]


def _sprite(w: int, h: int, seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    a = np.zeros((h, w, 4), dtype=np.uint8)
    a[2:-2, 2:-2, :3] = rng.integers(0, 256, size=(h - 4, w - 4, 3), dtype=np.uint8)
    a[2:-2, 2:-2, 3] = 255
    return Image.fromarray(a, "RGBA")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _overlap(a: list[int], b: list[int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


class FontTests(unittest.TestCase):
    def test_metrics(self) -> None:
        # BC18: 5x9 cell = 7 px caps + 2 px descender, 2 px leading; ADVANCE is the mono advance.
        self.assertEqual((GLYPH_W, GLYPH_H, ADVANCE, LINE_HEIGHT), (5, 9, 6, 11))
        self.assertEqual((font.CAP_HEIGHT, font.DESCENT, font.LEADING), (7, 2, 2))
        for ch in "gjpqy":  # descenders reach below the baseline
            self.assertTrue(any(GLYPHS[ch][font.CAP_HEIGHT:]), ch)
        for ch in "AHMxo":
            self.assertFalse(any(GLYPHS[ch][font.CAP_HEIGHT:]), ch)

    def test_all_printable_ascii_unique(self) -> None:
        ascii_chars = [chr(code) for code in range(32, 127)]
        for ch in ascii_chars:
            self.assertIn(ch, GLYPHS, repr(ch))
            rows = GLYPHS[ch]
            self.assertEqual(len(rows), GLYPH_H)
            self.assertTrue(all(0 <= r < (1 << GLYPH_W) for r in rows))
        # Round 2: printable ASCII (95) + the Latin-1 supplement 160..255 (96) = 191 glyphs.
        self.assertEqual(len(GLYPHS), 191)
        self.assertEqual(set(GLYPHS), set(ascii_chars) | {chr(c) for c in range(160, 256)})
        self.assertEqual(len({GLYPHS[c] for c in ascii_chars}), 95, "two ASCII glyphs share a bitmap")
        # The whole set is unique too once the accent rows above the caps are included, apart from the
        # deliberate look-alikes (no-break space, soft hyphen, multiplication sign).
        aliases = {"\u00a0": " ", "\u00ad": "-", "\u00d7": "x"}
        full = {c: font.GLYPHS_ABOVE.get(c, (0, 0)) + r for c, r in GLYPHS.items()}
        for a, b in aliases.items():
            self.assertEqual(full[a], full[b], (a, b))
        seen: dict[tuple[int, ...], str] = {}
        shared = []
        for c, r in full.items():
            if c not in aliases:
                if r in seen:
                    shared.append((seen[r], c))
                seen.setdefault(r, c)
        with self.subTest("latin1 bitmaps unique"):
            self.assertEqual(shared, [], "two glyphs share a bitmap")
        # Only the space (and the no-break space) is blank.
        self.assertEqual([c for c, r in GLYPHS.items() if not any(r)], [" ", "\u00a0"])

    def test_text_width(self) -> None:
        self.assertEqual(text_width(""), 0)
        self.assertEqual(text_width("A"), 5)
        # BC18: proportional by default: each glyph advances by its own width + 1 (no trailing gap).
        def prop(line: str) -> int:
            return sum(font.glyph_advance(c) for c in line) - 1
        self.assertEqual(text_width("abc"), prop("abc"))
        self.assertEqual(text_width("abc"), 16)  # c is 4 px wide
        self.assertEqual(text_width("Hi"), 7)
        self.assertEqual(text_width("abc", scale=3), prop("abc") * 3)
        self.assertEqual(text_width("ab\nabcd\nx"), prop("abcd"))
        # mono=True keeps the fixed advance (digits are tabular either way).
        self.assertEqual(text_width("abc", mono=True), 3 * ADVANCE - 1)
        self.assertEqual(text_width("abc", scale=3, mono=True), 3 * ADVANCE * 3 - 3)
        self.assertEqual(text_width("ab\nabcd\nx", mono=True), 4 * ADVANCE - 1)
        self.assertEqual(text_width("0123456789"), text_width("0123456789", mono=True))
        with self.assertRaises(ValueError):
            text_width("a", scale=0)

    def test_render_text_binary_and_single_color(self) -> None:
        color = (12, 200, 99)
        for scale in (1, 2, 3):
            im = render_text("Hello, World! ~{|}#@ 0123\nsecond_line-x", color=color, scale=scale)
            self.assertEqual(im.mode, "RGBA")
            self.assertEqual(im.width, text_width("Hello, World! ~{|}#@ 0123\nsecond_line-x", scale))
            self.assertEqual(im.height, (LINE_HEIGHT + GLYPH_H) * scale)
            a = np.asarray(im)
            self.assertEqual(set(np.unique(a[..., 3]).tolist()), {0, 255})
            ink = a[a[..., 3] == 255][:, :3]
            self.assertEqual({tuple(int(v) for v in c) for c in ink}, {color})

    def test_render_matches_glyph_bitmap(self) -> None:
        a = np.asarray(render_text("A", color=(255, 255, 255)))[..., 3] > 0
        for y, row in enumerate(GLYPHS["A"]):
            for x in range(GLYPH_W):
                self.assertEqual(bool(a[y, x]), bool(row & (1 << (GLYPH_W - 1 - x))))

    def test_draw_text_clips_and_only_touches_ink(self) -> None:
        bg = (20, 22, 34)
        im = Image.new("RGB", (20, 10), bg)
        draw_text(im, (-3, -2), "WWWWWW", (255, 0, 0))
        draw_text(im, (100, 100), "off", (255, 0, 0))
        cols = {c for _, c in im.getcolors(1 << 16)}
        self.assertEqual(cols, {bg, (255, 0, 0)})
        rgba = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        draw_text(rgba, (1, 0), "I", (1, 2, 3))
        a = np.asarray(rgba)
        self.assertEqual(set(np.unique(a[..., 3]).tolist()), {0, 255})

    def test_unknown_chars_fall_back(self) -> None:
        # Round 2: Latin-1 letters such as "é" are glyphs now; a character outside the font (and outside the
        # typographic aliases) still measures and renders as "?".
        self.assertIn("é", GLYPHS)
        self.assertNotIn("€", GLYPHS)
        self.assertEqual(text_width("€"), 5)
        self.assertEqual(np.asarray(render_text("€"))[..., 3].tolist(), np.asarray(render_text("?"))[..., 3].tolist())
        self.assertIs(font.GLYPHS, GLYPHS)


class LabelHelperTests(unittest.TestCase):
    def test_shared_prefix(self) -> None:
        self.assertEqual(shared_prefix(["ranger", "ranger_idle_0", "ranger_walk_1"]), "ranger")
        self.assertEqual(shared_prefix(["a_b_c", "a_b_d"]), "a_b")
        self.assertEqual(shared_prefix(["idle", "walk"]), "")
        self.assertEqual(shared_prefix(["solo_x"]), "")

    def test_wrap_and_ellipsize(self) -> None:
        lines = wrap_label("jump_takeoff_very_long_frame_name_that_needs_wrapping", 64)
        self.assertLessEqual(len(lines), 3)
        for ln in lines:
            self.assertLessEqual(text_width(ln), 64)
        self.assertIn("...", "".join(lines))
        self.assertEqual(ellipsize_middle("short", 64), "short")
        e = ellipsize_middle("abcdefghijklmnopqrstuvwxyz", 64)
        self.assertLessEqual(text_width(e), 64)
        self.assertTrue(e.startswith("abc") and e.endswith("z") and "..." in e)


class ContactSheetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _check_layout(self, sheet: Image.Image, rep: dict, max_width: int = 1600) -> None:
        self.assertLessEqual(sheet.width, max_width)
        self.assertEqual(list(sheet.size), rep["size"])
        boxes = [lab["box"] for lab in rep["labels"]]
        for i, lab in enumerate(rep["labels"]):
            bx, by, bw, bh = lab["box"]
            cx, cy, cw, ch = lab["cell"]
            self.assertEqual([cw, ch], rep["cell"])
            self.assertGreater(bx, cx, lab)
            self.assertLess(bx + bw, cx + cw, lab)
            self.assertGreaterEqual(by, cy)
            self.assertLessEqual(by + bh, cy + ch)
            self.assertLessEqual(len(lab["text"].split("\n")), 3)
            for j in range(i + 1, len(boxes)):
                self.assertFalse(_overlap(boxes[i], boxes[j]), (lab, rep["labels"][j]))
        cells = [lab["cell"] for lab in rep["labels"]]
        for i in range(len(cells)):
            for j in range(i + 1, len(cells)):
                self.assertFalse(_overlap(cells[i], cells[j]))
        self.assertLessEqual(rep["cols"], 12)

    def test_ranger_19_frames(self) -> None:
        items = [(f"ranger_{n}", _sprite(32, 32, i)) for i, n in enumerate(RANGER_FRAMES)]
        self.assertEqual(len(items), 19)
        paths = [self.tmp / "a" / "ranger.png", self.tmp / "b" / "ranger.png"]
        reps = []
        for p in paths:
            sheet, rep = render_contact_sheet(items, str(p))
            self._check_layout(sheet, rep)
            reps.append(rep)
        self.assertEqual(_sha(paths[0]), _sha(paths[1]))
        rep = reps[0]
        self.assertEqual(rep["header"], "ranger")
        self.assertEqual(rep["scale"], 3)
        self.assertGreater(rep["rows"], 1)
        texts = [lab["text"] for lab in rep["labels"]]
        self.assertEqual(texts[0], "idle_0")
        self.assertFalse(any(t.startswith("ranger_") for t in texts))
        self.assertIn("...", texts[17])

    def test_fx_11_kinds_x6_grouped(self) -> None:
        items = []
        groups = []
        for k, kind in enumerate(FX_KINDS_11):
            names = [f"{kind}_{i:02d}" for i in range(6)]
            groups.append((kind, names))
            items += [(n, _sprite(24, 24, k * 10 + i)) for i, n in enumerate(names)]
        self.assertEqual(len(items), 66)
        paths = [self.tmp / "fx1.png", self.tmp / "fx2.png"]
        for p in paths:
            sheet, rep = render_contact_sheet(items, str(p), groups=groups, header="fx")
            self._check_layout(sheet, rep)
        self.assertEqual(_sha(paths[0]), _sha(paths[1]))
        self.assertEqual(len(rep["labels"]), 66)
        self.assertEqual(rep["rows"], 11)
        self.assertEqual([g["title"] for g in rep["groups"]], FX_KINDS_11)
        # Each group starts on a fresh row, below its banner.
        for g in rep["groups"]:
            first = next(lab for lab in rep["labels"] if lab["group"] == g["title"])
            self.assertEqual(first["cell"][0], 8)
            self.assertGreater(first["cell"][1], g["box"][1] + g["box"][3] - 1)

    def test_wide_sprites_wrap_under_max_width(self) -> None:
        items = [(f"big_{i}", _sprite(120, 60, i)) for i in range(30)]
        sheet, rep = render_contact_sheet(items, max_width=900)
        self._check_layout(sheet, rep, 900)
        self.assertEqual(rep["scale"], 1)
        self.assertGreater(rep["rows"], 1)

    def test_status_colors_and_label_pixels_are_crisp(self) -> None:
        items = [("cand_a", _sprite(16, 16, 1)), ("cand_b", _sprite(16, 16, 2)), ("cand_c", _sprite(16, 16, 3))]
        bg = (20, 22, 34)
        cell_bg = (28, 32, 48)
        sheet, rep = render_contact_sheet(items, scale=2, status={"cand_a": "PASS", "cand_b": "FAIL", "c": "draft"},
                                          bg=bg, cell_bg=cell_bg)
        self.assertEqual(rep["scale"], 2)
        a = np.asarray(sheet)
        expected = {"a": (120, 235, 160), "b": (255, 110, 110), "c": (140, 156, 196)}
        for lab in rep["labels"]:
            x, y, w, h = lab["box"]
            region = {tuple(int(v) for v in c) for c in a[y:y + h, x:x + w].reshape(-1, 3)}
            self.assertEqual(region, {cell_bg, expected[lab["text"]]}, lab)

    def test_explicit_scale_validation_and_empty(self) -> None:
        with self.assertRaises(ValueError):
            render_contact_sheet([])
        with self.assertRaises(ValueError):
            render_contact_sheet([("x", _sprite(8, 8, 0))], scale=0)

    def test_anim_sheet_delegates_and_groups(self) -> None:
        from mode8.anim import save_anim_sheet

        master = _sprite(32, 32, 0)
        frames = {n: _sprite(32, 32, i + 1) for i, n in enumerate(RANGER_FRAMES)}
        anims = {"idle": {"frames": RANGER_FRAMES[:4]}, "walk": {"frames": RANGER_FRAMES[4:10]}}
        p = self.tmp / "nested" / "anim.png"
        self.assertEqual(save_anim_sheet(master, frames, "ranger", str(p), animations=anims), str(p))
        with Image.open(p) as im:
            self.assertLessEqual(im.width, 1600)
        p2 = self.tmp / "anim_plain.png"
        save_anim_sheet(master, frames, "ranger", str(p2))  # legacy positional call
        self.assertTrue(p2.exists())

    def test_review_sheet_delegates(self) -> None:
        from mode8.gen import _save_review_sheet

        items = [(f"#{i} {'PASS' if i % 2 else 'FAIL'} c=12", _sprite(32, 32, i), "ok" if i % 2 else "fail")
                 for i in range(4)]
        p = self.tmp / "rev" / "sheet.png"
        _save_review_sheet(items, str(p))
        self.assertTrue(p.exists())


if __name__ == "__main__":
    unittest.main()
