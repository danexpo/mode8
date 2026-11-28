"""JavaScript checks for the Studio front end: syntax of every static script + Node unit tests.

Skipped cleanly when ``node`` is not on PATH. The Node tests use only the built-in ``node:test``
runner (no npm packages). A headless-Chromium smoke test of the CDP harness runs when a browser
is available (see ``tests/browser_harness.py``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "mode8" / "studio" / "static"
JS_TESTS = ROOT / "tests" / "js"
NODE = shutil.which("node")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_harness import BrowserSession, JavaScriptError, skip_without_browser  # noqa: E402


def _node(*args: str, stdin: str | None = None, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, *args], input=stdin, capture_output=True, text=True, cwd=ROOT,
                          timeout=timeout, env={**os.environ, "NO_COLOR": "1"})


def _node_major() -> int:
    try:
        return int(_node("--version", timeout=30).stdout.strip().lstrip("v").split(".")[0])
    except (ValueError, IndexError, OSError, subprocess.SubprocessError):
        return 0


NODE_MAJOR = _node_major() if NODE else 0


def _check_esm(path: Path) -> list[str]:
    """Problems `node` finds in one script, which the browser loads as an ES module.

    ``node --input-type=module --check`` (source on stdin) always parses it as a module and is the
    authoritative check on any Node version. Plain ``node --check file.js`` relies on module-syntax
    detection, which only exists from Node 22 (and some 22.x releases accept a syntax error inside
    an ``export`` statement that way), so it runs as an extra check on Node 22+ only.
    """
    problems = []
    p = _node("--input-type=module", "--check", stdin=path.read_text(encoding="utf-8"))
    if p.returncode != 0:
        problems.append(f"node --input-type=module --check < {path.name}:\n{p.stderr.strip()}")
    if NODE_MAJOR >= 22:
        p = _node("--check", str(path))
        if p.returncode != 0:
            problems.append(f"node --check {path.name}:\n{p.stderr.strip()}")
    return problems


@unittest.skipUnless(NODE, "node is not installed")
class NodeJsTests(unittest.TestCase):
    def test_static_js_syntax(self):
        files = sorted(STATIC.glob("*.js"))
        self.assertTrue(files, f"no .js files in {STATIC}")
        for path in files:
            with self.subTest(file=path.name):
                found = _check_esm(path)
                self.assertEqual(found, [], "\n\n".join(found))

    def test_syntax_check_rejects_a_broken_module(self):
        # Guards the checker itself: a broken export must fail on every supported Node version.
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "broken.js"
            bad.write_text("export const answer = ;\n", encoding="utf-8")
            self.assertTrue(_check_esm(bad), "syntax checker accepted a broken ES module")
            good = Path(td) / "fine.js"
            good.write_text("export const answer = 42;\n", encoding="utf-8")
            self.assertEqual(_check_esm(good), [])

    def test_node_unit_tests(self):
        tests = sorted(str(p.relative_to(ROOT)) for p in JS_TESTS.glob("*.test.mjs"))
        self.assertTrue(tests, f"no *.test.mjs files in {JS_TESTS}")
        p = _node("--test", "--test-reporter=tap", *tests, timeout=300)
        report = (p.stdout + p.stderr).strip()
        self.assertEqual(p.returncode, 0, f"node --test failed:\n{report[-6000:]}")
        self.assertRegex(report, r"(?m)^# fail 0$", report[-2000:])
        self.assertNotRegex(report, r"(?m)^# pass 0$", "node --test ran no tests")


@skip_without_browser
class BrowserHarnessSmokeTest(unittest.TestCase):
    """The CDP harness can launch, navigate, evaluate, wait and screenshot, then clean up."""

    def test_session_round_trip(self):
        html = ("<!doctype html><title>harness</title><body style='margin:0;background:#0f0'>"
                "<script>setTimeout(() => { window.ready = 'yes'; }, 150)</script></body>")
        with tempfile.TemporaryDirectory() as td:
            page = Path(td) / "page.html"
            page.write_text(html, encoding="utf-8")
            shot = Path(td) / "shot.png"
            with BrowserSession(viewport=(320, 200)) as b:
                profile = b._profile
                self.assertTrue(profile and os.path.isdir(profile))
                b.goto(page.as_uri())
                self.assertEqual(b.evaluate("document.title"), "harness")
                self.assertEqual(b.evaluate("[innerWidth, innerHeight]"), [320, 200])
                self.assertEqual(b.evaluate("Promise.resolve(6 * 7)"), 42)
                self.assertIsNone(b.evaluate("undefined"))
                self.assertEqual(b.wait_for("window.ready", timeout=5), "yes")
                with self.assertRaises(JavaScriptError):
                    b.evaluate("(() => { throw new Error('boom'); })()")
                with self.assertRaises(JavaScriptError):
                    b.evaluate("Promise.reject(new Error('nope'))")
                png = b.screenshot(shot)
                self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(shot.read_bytes(), png)
                proc = b._proc
            self.assertIsNotNone(proc.poll(), "browser process still running after close()")
            self.assertFalse(os.path.exists(profile), "temporary profile dir was not removed")


if __name__ == "__main__":
    unittest.main()
