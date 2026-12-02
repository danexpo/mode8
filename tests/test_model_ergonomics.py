"""Regression tests for benchmark-driven model ergonomics fixes (v1.0.1).

Covers:
1. `value_structure` standalone dark-share warning vs hard error and 2-step secondary group tolerance.
2. Positional `KINDS` alias on `mode8 ui` and `mode8 fx` (backwards-compatible with `--kinds`).
3. Transparent-prompt background/scenery guardrails in `mode8.gen`.
"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8 import cli, gen
from mode8 import quality as Q
from mode8.lint import lint_image


def _rules(issues: list[dict]) -> set[str]:
    return {e["rule"] for e in issues}


def _run_cli(*argv: str) -> tuple[int, dict]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["--json", *argv])
    raw = out.getvalue().strip() or err.getvalue().strip()
    return code, json.loads(raw) if raw.startswith("{") else {"raw": raw}


class TestValueStructureCalibration(unittest.TestCase):
    def _dark_cloak_sprite(self, dark_rows: int) -> Image.Image:
        """Sprite with a 3-step shaded body plus `dark_rows` of near-black interior."""
        a = np.zeros((40, 40, 4), dtype=np.uint8)
        a[2:38, 2:38] = (12, 10, 20, 255)  # silhouette outline
        # Fill interior (34x34 = 1156 px) with 3-step purple ramp + near-black cloak rows
        a[3:37, 3:37] = (92, 60, 148, 255)
        a[3:12, 3:37] = (148, 108, 212, 255)
        a[12:20, 3:37] = (64, 42, 108, 255)
        if dark_rows > 0:
            a[37 - dark_rows:37, 3:37] = (24, 20, 52, 255)  # L ~ 0.216 (<= VALUE_DARK_L)
        return Image.fromarray(a, "RGBA")

    def test_standalone_moderate_dark_share_warns_not_errors(self) -> None:
        # ~41% near-black interior (14/34 rows) — typical dark kimono/cloak in cyberpunk_neon
        im = self._dark_cloak_sprite(14)
        vs = Q.value_structure(im)
        self.assertGreater(vs["dark_share"], Q.VALUE_DARK_SHARE)
        self.assertLessEqual(vs["dark_share"], Q.VALUE_DARK_SHARE_STANDALONE)

        rep = lint_image(im, art_type="sprite")
        self.assertNotIn("value_structure", _rules(rep["errors"]))
        self.assertIn("value_structure", _rules(rep["warnings"]))

        # With a bright reference render, crushing to 41% near-black STILL fails hard.
        bright_ref = self._dark_cloak_sprite(0)
        rep_crushed = lint_image(im, art_type="sprite", reference=bright_ref)
        self.assertIn("value_structure", _rules(rep_crushed["errors"]))

    def test_standalone_extreme_dark_share_still_errors(self) -> None:
        # >60% near-black interior (24/34 rows) — genuinely crushed silhouette
        im = self._dark_cloak_sprite(24)
        vs = Q.value_structure(im)
        self.assertGreater(vs["dark_share"], Q.VALUE_DARK_SHARE_STANDALONE)
        rep = lint_image(im, art_type="sprite")
        self.assertFalse(rep["pass"])
        self.assertIn("value_structure", _rules(rep["errors"]))

    def test_two_step_secondary_group_warns_when_main_group_is_shaded(self) -> None:
        a = np.zeros((40, 40, 4), dtype=np.uint8)
        a[2:38, 2:38] = (12, 10, 20, 255)
        # Main purple group: ~70% of interior with 3 clear value steps
        a[3:11, 3:37] = (160, 120, 224, 255)
        a[11:19, 3:37] = (104, 68, 168, 255)
        a[19:27, 3:37] = (68, 44, 114, 255)
        # Secondary cyan trim group: ~29% of interior with 2 clear value steps
        a[27:32, 3:37] = (48, 220, 235, 255)
        a[32:37, 3:37] = (32, 150, 178, 255)
        im = Image.fromarray(a, "RGBA")
        rep = lint_image(im, art_type="sprite")
        self.assertNotIn("value_structure", _rules(rep["errors"]))
        self.assertIn("value_structure", _rules(rep["warnings"]))

        # A 1-step unshaded secondary group STILL fails hard.
        a[32:37, 3:37] = (48, 220, 235, 255)
        rep_flat = lint_image(Image.fromarray(a, "RGBA"), art_type="sprite")
        self.assertIn("value_structure", _rules(rep_flat["errors"]))


class TestPositionalKindsCli(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_ui_accepts_positional_kinds_and_rejects_conflict(self) -> None:
        code, res = _run_cli("ui", "dialog_box", "--style", "pc98", "--palette", "pc98_16",
                             "--formats", "png", "--out-dir", str(self.dir / "u1"))
        self.assertEqual(code, 0, res)
        self.assertEqual(list(res["pieces"].keys()), ["dialog_box"])

        code, res = _run_cli("ui", "dialog_box", "panel", "--formats", "png", "--out-dir", str(self.dir / "u2"))
        self.assertEqual(code, 0, res)
        self.assertEqual(sorted(res["pieces"].keys()), ["dialog_box", "panel"])

        # Passing both positional and --kinds fails cleanly with exit 2
        code, res = _run_cli("ui", "dialog_box", "--kinds", "panel", "--out-dir", str(self.dir / "u3"))
        self.assertEqual(code, 2, res)

    def test_fx_accepts_positional_kinds_and_requires_one(self) -> None:
        code, res = _run_cli("fx", "sparkle", "--frame-count", "2", "--out-dir", str(self.dir / "fx1"))
        self.assertEqual(code, 0, res)
        self.assertIn("sparkle", res["effects"])

        code, res = _run_cli("fx", "sparkle", "explosion", "--frame-count", "2", "--out-dir", str(self.dir / "fx2"))
        self.assertEqual(code, 0, res)
        self.assertEqual(sorted(res["effects"].keys()), ["explosion", "sparkle"])

        # Omitting both positional and --kinds fails cleanly with exit 2
        code, res = _run_cli("fx", "--out-dir", str(self.dir / "fx3"))
        self.assertEqual(code, 2, res)

        # Passing both positional and --kinds fails cleanly with exit 2
        code, res = _run_cli("fx", "sparkle", "--kinds", "explosion", "--out-dir", str(self.dir / "fx4"))
        self.assertEqual(code, 2, res)


class TestTransparentPromptGuardrails(unittest.TestCase):
    def test_scenery_detector_catches_leaks_and_ignores_clean_prompts(self) -> None:
        qwen9b_prompt = (
            "cyberpunk ronin warrior in full plate armor, holding a katana, side profile facing right, "
            "dramatic cyberpunk city background with rain-slicked streets and towering skyscrapers, "
            "neon signs reflecting on wet pavement, 16-bit pixel art style"
        )
        hits = gen.transparent_prompt_scenery_terms(qwen9b_prompt)
        self.assertTrue(hits)
        self.assertIn("city background", hits)
        self.assertIn("skyscrapers", hits)
        self.assertIn("wet pavement", hits)

        for clean in (
            "cyberpunk ronin, straw kasa hat, dark armored kimono jacket with neon magenta trim, glowing cyan katana",
            "ranger in a green cape",
            "knight on a flat magenta background",
            "knight on a #ff00ff background",
            "woman detective bust, transparent background",
            "custom background knight",
            "streetwear ninja with sky-blue scarf, no scenery",
        ):
            self.assertEqual(gen.transparent_prompt_scenery_terms(clean), [], clean)

    def test_prepare_prompt_reinforces_only_when_scenery_detected(self) -> None:
        leaky = "cyberpunk ronin in front of towering skyscrapers and city background"
        prepared = gen._prepare_prompt(leaky, "kleinedit", "sprite", transparent=True)
        self.assertIn("Ignore any background or scenery described above", prepared)
        # Re-preparing never duplicates the override cue
        again = gen._prepare_prompt(prepared, "kleinedit", "sprite", transparent=True)
        self.assertEqual(again.count("Ignore any background or scenery described above"), 1)
        # Raw mode is untouched
        self.assertEqual(gen._prepare_prompt(leaky, "kleinedit", "sprite", transparent=True, prompt_mode="raw"), leaky)
        # Opaque scene is untouched
        opaque = gen._prepare_prompt(leaky, "style", "scene", transparent=False)
        self.assertNotIn("Ignore any background", opaque)

    def test_generate_emits_warning_for_scenery_on_transparent_render(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            draft = Path(td) / "draft.png"
            out = Path(td) / "out.png"
            im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            Image.fromarray(np.full((16, 16, 4), (120, 80, 180, 255), np.uint8), "RGBA")
            im.paste((120, 80, 180, 255), (8, 8, 24, 24))
            im.save(draft)
            raw = Image.new("RGB", (512, 512), (255, 0, 255))
            raw.paste((120, 80, 180), (160, 160, 352, 352))
            def fake_render(idx, pid, raw_path, *args, **kwargs):
                raw.save(raw_path)
                return None

            with mock.patch.object(gen, "check_comfy"), \
                 mock.patch.object(gen, "prepare_model_family", return_value=False), \
                 mock.patch.object(gen, "_upload_draft", return_value=("d.png", (512, 512), (128, 128, 384, 384))), \
                 mock.patch.object(gen, "_submit", return_value="pid-1"), \
                 mock.patch.object(gen, "_render_one", side_effect=fake_render):
                res = gen.generate_asset(
                    "ronin warrior, dramatic city background with skyscrapers",
                    str(out),
                    draft_path=str(draft),
                    art_type="sprite",
                    passes=1,
                    n=1,
                    seed=1,
                )
        self.assertTrue(any("prompt describes background/scenery" in w for w in res["warnings"]), res["warnings"])


if __name__ == "__main__":
    unittest.main()
