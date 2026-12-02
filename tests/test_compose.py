"""Unit, CLI, and MCP tests for `mode8 compose vn` and `mode8 compose iso`."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import cli, mcp_server
from mode8.compose import compose_iso, compose_vn
from mode8.drafts import make_draft
from mode8.pixelize import load_palette_set, resolve_palette


def _run_cli(*argv: str) -> tuple[int, dict]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["--json", *argv])
    raw = out.getvalue().strip() or err.getvalue().strip()
    return code, json.loads(raw) if raw.startswith("{") else {"raw": raw}


class TestComposeVN(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        # 256x160 midnight backdrop in pc98_16
        bd = Image.new("RGB", (256, 160), (20, 20, 44))
        for y in range(60, 120):
            for x in range(256):
                if (x + y) % 4 == 0:
                    bd.putpixel((x, y), (40, 60, 108))
        self.backdrop = self.dir / "backdrop.png"
        bd.save(self.backdrop)

        # 96x120 transparent bust with bright red bottom hem so hem-clipping is verifiable
        bust = Image.new("RGBA", (96, 120), (0, 0, 0, 0))
        arr = np.asarray(bust).copy()
        arr[10:110, 20:76] = (180, 140, 112, 255)
        arr[110:120, 20:76] = (236, 44, 68, 255)  # bottom 10px coat hem
        self.bust = self.dir / "bust.png"
        Image.fromarray(arr, "RGBA").save(self.bust)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_vn_composites_clips_hem_wraps_text_and_locks_palette(self) -> None:
        out = self.dir / "scene.png"
        res = compose_vn(
            str(self.backdrop),
            str(out),
            bust_path=str(self.bust),
            bust_align="right",
            ui_style="pc98",
            speaker="Detective",
            text="The last train left at midnight. Only the rain stayed.",
            palette_path="pc98_16",
            preview_scale=2,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["pass"], res["lint"])
        self.assertTrue(out.exists())
        self.assertTrue(Path(res["preview"]).exists())
        self.assertEqual(len(res["wrapped_lines"]), 2)
        self.assertEqual(res["warnings"], [])

        # Over-long 3+ line dialogue emits a clear truncation warning instead of overflowing the border
        over = compose_vn(
            str(self.backdrop),
            str(self.dir / "over.png"),
            speaker="Detective",
            text="The last train left at midnight and only the neon rain stayed behind to keep me company tonight.",
            palette_path="pc98_16",
        )
        self.assertTrue(over["truncated_lines"])
        self.assertTrue(any("exceeding" in w for w in over["warnings"]), over["warnings"])

        # Every pixel must be inside pc98_16
        pal_set = load_palette_set(resolve_palette("pc98_16"))
        arr = np.asarray(Image.open(out).convert("RGB"))
        cols = {tuple(int(v) for v in c) for c in np.unique(arr.reshape(-1, 3), axis=0)}
        self.assertTrue(cols <= pal_set, cols - pal_set)

        # Zero bright-red hem pixels may leak below the dialog box bottom edge (y >= by + bh)
        _, by, _, bh = res["box"]
        below = arr[by + bh:, :, :]
        red_leaks = ((below[..., 0] > 200) & (below[..., 1] < 80)).sum()
        self.assertEqual(int(red_leaks), 0)

    def test_vn_warns_on_non_latin1_characters(self) -> None:
        out = self.dir / "jp.png"
        res = compose_vn(
            str(self.backdrop),
            str(out),
            text="雨は止まない...",
            palette_path="pc98_16",
        )
        self.assertTrue(any("non-Latin-1" in w for w in res["warnings"]), res["warnings"])

    def test_vn_cli_and_mcp_parity(self) -> None:
        out_cli = self.dir / "cli_vn.png"
        code, res = _run_cli(
            "compose", "vn", str(self.backdrop),
            "--bust", str(self.bust),
            "--speaker", "Aoi",
            "--text", "The 00:15 express is never late.",
            "--palette", "pc98_16",
            "--out", str(out_cli),
        )
        self.assertEqual(code, 0, res)
        self.assertTrue(res["ok"])
        self.assertTrue(out_cli.exists())

        out_mcp = self.dir / "mcp_vn.png"
        rep, previews, is_err = mcp_server.call_tool_sync("mode8_compose_vn", {
            "backdrop": str(self.backdrop),
            "bust": str(self.bust),
            "speaker": "Aoi",
            "text": "The 00:15 express is never late.",
            "palette": "pc98_16",
            "out": str(out_mcp),
        })
        self.assertFalse(is_err, rep)
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["pass"])
        self.assertEqual(len(previews), 1)
        self.assertTrue(out_mcp.exists())


class TestComposeIso(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.hero = self.dir / "hero.png"
        self.slime = self.dir / "slime.png"
        make_draft("knight_right", str(self.hero), palette_path="isometric_terracotta", size=(24, 28))
        make_draft("slime", str(self.slime), palette_path="isometric_terracotta", size=(20, 18))

        self.spec_dict = {
            "size": [320, 180],
            "palette": "isometric_terracotta",
            "step_height": 8,
            "tiles": {
                "G": "kind:iso_grass",
                "S": "kind:iso_paving",
                "W": "kind:iso_tile",
            },
            "grid": [
                ["S:2", "S:2", "G:1", "W:0"],
                ["S:2", "G:1", "G:1", "W:0"],
                ["G:1", "G:1", "G:0", "W:0"],
                ["W:0", "G:0", "G:0", "W:0"],
            ],
            "props": [
                {"image": "kind:iso_tree", "col": 0, "row": 2},
            ],
            "units": [
                {"image": str(self.hero), "col": 1, "row": 1, "facing": "right"},
                {
                    "image": str(self.slime),
                    "col": 2,
                    "row": 2,
                    "facing": "left",
                    "recolor": {"target_palette": "nes_crimson_hero"},
                },
            ],
            "hud": [
                {"kind": "panel", "pos": "top_left", "text": "PLAYER PHASE\nTURN 3", "style": "bevel"},
                {"kind": "panel", "pos": "bottom_left", "text": "SIR ALDEN LV7", "hp": [24, 30], "style": "bevel"},
            ],
        }
        self.spec_file = self.dir / "map.json"
        self.spec_file.write_text(json.dumps(self.spec_dict), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_iso_composites_stepped_map_recolor_hud_and_passes_lint(self) -> None:
        out = self.dir / "tactics.png"
        res = compose_iso(str(self.spec_file), str(out), preview_scale=2)
        self.assertTrue(res["ok"])
        self.assertTrue(res["pass"], res["lint"])
        self.assertEqual(res["size"], [320, 180])
        self.assertEqual(res["cells"], 16)
        self.assertEqual(res["entities"], 3)
        self.assertEqual(len(res["hud_panels"]), 2)
        self.assertTrue(Path(res["preview"]).exists())

        # Every HUD panel must sit strictly inside canvas bounds
        for x, y, w, h in res["hud_panels"]:
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + w, 320)
            self.assertLessEqual(y + h, 180)

        # Every pixel must be inside isometric_terracotta
        pal_set = load_palette_set(resolve_palette("isometric_terracotta"))
        arr = np.asarray(Image.open(out).convert("RGB"))
        cols = {tuple(int(v) for v in c) for c in np.unique(arr.reshape(-1, 3), axis=0)}
        self.assertTrue(cols <= pal_set, cols - pal_set)

    def test_iso_cli_and_mcp_inline_spec(self) -> None:
        out_cli = self.dir / "cli_iso.png"
        code, res = _run_cli("compose", "iso", str(self.spec_file), "--out", str(out_cli))
        self.assertEqual(code, 0, res)
        self.assertTrue(res["pass"])
        self.assertTrue(out_cli.exists())

        out_mcp = self.dir / "mcp_iso.png"
        rep, previews, is_err = mcp_server.call_tool_sync("mode8_compose_iso", {
            "spec": self.spec_dict,
            "out": str(out_mcp),
        })
        self.assertFalse(is_err, rep)
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["pass"])
        self.assertEqual(len(previews), 1)
        self.assertTrue(out_mcp.exists())


if __name__ == "__main__":
    unittest.main()
