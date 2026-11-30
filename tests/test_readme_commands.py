"""Every offline `mode8 ...` command in README.md runs as documented.

The test extracts the ```bash code blocks of README.md, joins `\\` line continuations, drops
comments, and keeps the lines that start with `mode8 `. They run in README order, in one temporary
working directory, as real subprocesses (`python -c "from mode8.cli import main; ..."`, so no
installed console script is needed). Each must exit with a documented code -- 0, or 1
(`CHECK_FAILED`) for the check commands in `CHECK_COMMANDS` -- and print exactly one JSON object
on stdout.

Skipped commands -- the explicit skip list `SKIP` below, keyed by subcommand -- need something the
offline suite does not have: a local ComfyUI / GPU (`gen`, `inpaint`, `doctor`), the network
(`setup` downloads model weights), or they start long-running servers (`studio`, `mcp`). To keep the
pipeline's inputs existing, a skipped `gen` / `inpaint` whose output a later command reads is
replaced by a stand-in: its `--draft` (or the README's draft) copied to its `--out`. The other inputs
the README assumes the reader already has (a sprite strip, an `.aseprite` file, a layer image, a cast
manifest) are created as fixtures in `FIXTURES`.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
README = REPO / "README.md"

# subcommand -> why it cannot run in the offline suite
SKIP = {
    "gen": "needs a local ComfyUI server and GPU",
    "inpaint": "needs a local ComfyUI server and GPU",
    "doctor": "probes a local ComfyUI server",
    "setup": "downloads model weights from the network",
    "studio": "starts the long-running local web GUI",
    "mcp": "starts the long-running stdio MCP server",
}
# Check commands: exit 1 (exitcodes.CHECK_FAILED) is a documented result, not an error.
CHECK_COMMANDS = {"lint", "verify"}

RUNNER = "import sys; from mode8.cli import main; sys.exit(main())"
# Durability is not what this test checks, and on a disk-backed temp dir fsync is half the time of the two
# `init --template` runs: by default the commands run with `os.fsync` stubbed out (every write is still the
# real atomic temp file + rename). MODE8_FULL_MATRIX=1 runs them exactly as a reader would (RUNNER).
FAST_RUNNER = "import os, sys; os.fsync = lambda fd: None; from mode8.cli import main; sys.exit(main())"


def readme_commands(text: str) -> list[tuple[int, str]]:
    """`(line number, command)` for every `mode8 ...` line of the ```bash blocks, in order."""
    out = []
    for m in re.finditer(r"^```bash\n(.*?)^```", text, re.S | re.M):
        first = text[: m.start()].count("\n") + 2
        logical, start = "", None
        for i, line in enumerate(m.group(1).splitlines()):
            stripped = line.strip()
            if start is None:
                if not stripped or stripped.startswith("#"):
                    continue
                start = first + i
            logical += stripped[:-1].rstrip() + " " if stripped.endswith("\\") else stripped
            if stripped.endswith("\\"):
                continue
            if logical.startswith("mode8 "):
                out.append((start, logical))
            logical, start = "", None
    return out


def _opt(argv: list[str], flag: str) -> str | None:
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None


def _fixtures(cwd: Path) -> None:
    """Inputs the README assumes the reader already has."""
    rng = np.random.default_rng(42)

    def sprite(w: int, h: int) -> Image.Image:
        a = np.zeros((h, w, 4), dtype=np.uint8)
        a[2:-2, 2:-2, :3] = rng.choice(np.array([(200, 40, 40), (240, 200, 60), (60, 120, 200)], np.uint8),
                                       (h - 4, w - 4))
        a[2:-2, 2:-2, 3] = 255
        return Image.fromarray(a, "RGBA")

    (cwd / "sheets").mkdir()
    strip = Image.new("RGBA", (64, 16), (0, 0, 0, 0))
    for i in range(4):
        strip.paste(sprite(16, 16), (16 * i, 0))
    strip.save(cwd / "sheets" / "slime_strip.png")

    from mode8.aseprite import write_aseprite

    (cwd / "art").mkdir()
    frames = {"idle": sprite(24, 16), "run_0": sprite(24, 16), "run_1": sprite(24, 16)}
    eyes = {k: sprite(24, 16) for k in frames}
    write_aseprite(str(cwd / "art" / "wolf.aseprite"), frames,
                   layers=[{"name": "Eyes", "frames": eyes, "opacity": 200}])
    sprite(24, 16).save(cwd / "art" / "scar.png")
    (cwd / "cast.json").write_text(json.dumps({
        "palette": "nes_crimson_hero",
        "members": [{"name": "knight", "archetype": "knight_right", "prompt": "armored knight"},
                    {"name": "slime", "archetype": "slime", "prompt": "green slime"}],
    }), encoding="utf-8")


def _stand_in(cwd: Path, argv: list[str], last_draft: Path | None) -> None:
    """A skipped `gen` / `inpaint` still leaves its `--out` behind for the commands after it."""
    out = _opt(argv, "--out")
    if not out or (cwd / out).exists():
        return
    src = _opt(argv, "--draft")
    src_path = cwd / src if src else last_draft
    if src_path is None or not src_path.is_file():
        return
    (cwd / out).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_path, cwd / out)


class ReadmeCommandsTest(unittest.TestCase):
    def test_extraction(self) -> None:
        cmds = readme_commands(README.read_text(encoding="utf-8"))
        self.assertGreater(len(cmds), 40)
        from mode8.cli import _build_parser

        sub = next(a for a in _build_parser()._actions if getattr(a, "choices", None) and "init" in a.choices)
        for line, cmd in cmds:
            with self.subTest(line=line):
                self.assertIn(shlex.split(cmd)[1], sub.choices, f"README.md:{line}: unknown subcommand: {cmd}")
                self.assertNotIn("\\", cmd)
        # Continuations are joined into one command.
        self.assertTrue(any(c.startswith("mode8 export assets/hero --out-dir exports/web --name hero --format")
                            for _, c in cmds))

    def test_offline_readme_commands(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="mode8-readme-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        cwd = tmp / "work"
        cwd.mkdir()
        _fixtures(cwd)
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(REPO), os.environ.get("PYTHONPATH")])),
                   COMFY_URL="http://127.0.0.1:9", PYTHONWARNINGS="error")
        runner = RUNNER if os.environ.get("MODE8_FULL_MATRIX") else FAST_RUNNER
        ran, skipped = 0, []
        last_draft: Path | None = None
        cmds = readme_commands(README.read_text(encoding="utf-8"))
        for line, cmd in cmds:
            argv = shlex.split(cmd)
            subcmd = argv[1]
            if subcmd in SKIP:
                skipped.append(subcmd)
                if subcmd in ("gen", "inpaint"):
                    _stand_in(cwd, argv, last_draft)
                continue
            with self.subTest(line=line, cmd=cmd):
                proc = subprocess.run([sys.executable, "-c", runner, *argv[1:]], cwd=cwd, env=env,
                                      capture_output=True, text=True, timeout=180)
                allowed = {0, 1} if subcmd in CHECK_COMMANDS else {0}
                self.assertIn(proc.returncode, allowed,
                              f"README.md:{line}: `{cmd}` exited {proc.returncode}\n"
                              f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}")
                try:
                    doc = json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    self.fail(f"README.md:{line}: `{cmd}` did not print exactly one JSON object ({exc}):\n"
                              f"{proc.stdout[:2000]}")
                self.assertIsInstance(doc, dict, f"README.md:{line}")
                self.assertNotIn("Traceback", proc.stderr, f"README.md:{line}")
            ran += 1
            if subcmd == "draft":
                last_draft = cwd / _opt(argv, "--out")
        self.assertEqual(ran + len(skipped), len(cmds))
        self.assertGreaterEqual(ran, 35)
        self.assertEqual(set(skipped), set(SKIP), "every skip-list entry should still match a README command")


if __name__ == "__main__":
    unittest.main()
