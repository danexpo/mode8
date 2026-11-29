"""docs/CONTRACT.md is the rendered `mode8 schema` (python -m mode8.contract) and must never drift from it."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from mode8.contract import EXPORT_FILES, render_markdown
from mode8.export import EXPORT_FORMATS, export_sprites

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "docs" / "CONTRACT.md"
REGEN = "python -m mode8.contract --write docs/CONTRACT.md"


class TestContractDoc(unittest.TestCase):
    def test_contract_md_is_in_sync_with_the_generator(self) -> None:
        self.assertTrue(CONTRACT.is_file(), f"docs/CONTRACT.md is missing; run: {REGEN}")
        self.assertEqual(CONTRACT.read_text(encoding="utf-8"), render_markdown(),
                         f"docs/CONTRACT.md is out of date; review the surface change, then run: {REGEN}")

    def test_check_mode_and_stdout(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        ok = subprocess.run([sys.executable, "-m", "mode8.contract", "--check", str(CONTRACT)], env=env,
                            capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            stale = Path(tmp) / "CONTRACT.md"
            stale.write_text("stale\n", encoding="utf-8")
            bad = subprocess.run([sys.executable, "-m", "mode8.contract", "--check", str(stale)], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertIn("out of date", bad.stderr)

    def test_every_export_format_has_its_file_names_documented(self) -> None:
        self.assertEqual(set(EXPORT_FILES), set(EXPORT_FORMATS))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "f.png"
            im = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
            for x in range(2, 6):
                for y in range(2, 6):
                    im.putpixel((x, y), (0xd0, 0x30, 0x30, 255))
            im.save(src)
            for fmt in EXPORT_FORMATS:
                with self.subTest(fmt=fmt):
                    out = Path(tmp) / fmt
                    export_sprites(str(src), str(out), name="hero", formats=[fmt],
                                   palette=["#000000", "#d03030"])
                    documented = EXPORT_FILES[fmt].replace("<name>", "hero")
                    # `<anim>` stands for each animation name (gif writes one GIF per animation, BC17)
                    patterns = [re.escape(t).replace(re.escape("<anim>"), r"[A-Za-z0-9_.-]+")
                                for t in re.findall(r"`([^`]+)`", documented)]
                    for f in sorted(p.name for p in out.iterdir()):
                        self.assertTrue(any(re.fullmatch(pat, f) for pat in patterns),
                                        f"{fmt} writes {f}, not listed in EXPORT_FILES ({documented})")


if __name__ == "__main__":
    unittest.main()
