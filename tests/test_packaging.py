"""Packaging contract: pyproject metadata, the shipped package data, the wheel/sdist, and the CI workflows.

* Static checks (always run): single-sourced version, classifiers, package-data globs, the Godot
  templates living inside the package, and the workflow YAML (PyYAML if importable, else a system
  ``python3`` that has it, else a minimal text check).
* Build checks: the source tree is copied to a temp dir (so nothing touches ``build/`` or
  ``*.egg-info`` in the checkout) and built with ``python -m build`` (wheel + sdist) when the
  ``build`` frontend is installed, else ``pip wheel`` (wheel only). Builds use an isolated build
  environment, so they skip cleanly when setuptools cannot be fetched (offline).
* Install check: the wheel goes into a fresh temp venv with ``--no-deps --no-index``; the running
  interpreter's site-packages are appended via a ``.pth`` file so pillow/numpy resolve without network
  (``.pth`` files inside them, such as an editable ``mode8`` hook, are not executed).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import site
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
import unittest
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "mode8"
WORKFLOWS = ROOT / ".github" / "workflows"
CI_YML = WORKFLOWS / "ci.yml"
RELEASE_YML = WORKFLOWS / "release.yml"

# Top-level entries copied into the throwaway build tree (everything an sdist may need).
SOURCE_ENTRIES = ("pyproject.toml", "MANIFEST.in", "README.md", "LICENSE", "CHANGELOG.md", "SKILL.md",
                  "mode8", "docs", "tests")
COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.py[cod]", "node_modules", "*.egg-info", ".godot",
                                     ".pytest_cache")
# pip/build output that means "could not reach an index", i.e. offline — skip rather than fail.
OFFLINE_MARKERS = ("No matching distribution found", "Could not find a version that satisfies",
                   "Failed to establish a new connection", "Temporary failure in name resolution",
                   "Name or service not known", "Network is unreachable", "NewConnectionError",
                   "ConnectTimeout", "ReadTimeout", "Max retries exceeded")
REQUIRED_CI_JOBS = {"test", "js", "godot", "conformance", "lua", "e2e", "package", "smoke"}


def _version() -> str:
    from mode8 import __version__
    return __version__


def _package_files(*patterns: str) -> list[str]:
    """Source files under mode8/ matching the globs, as wheel archive names (``mode8/...``)."""
    out: set[str] = set()
    for pattern in patterns:
        out.update(p.relative_to(ROOT).as_posix() for p in PKG.glob(pattern) if p.is_file())
    return sorted(out)


def _have_build_frontend() -> bool:
    # A bare ``build/`` directory in the checkout imports as a namespace package; it is not the frontend.
    try:
        spec = importlib.util.find_spec("build")
    except (ImportError, ValueError):
        return False
    return bool(spec and spec.origin and spec.origin not in ("namespace", "built-in"))


def _run(cmd: list[str], cwd: Path, timeout: float = 600) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "PIP_REQUIRE_VIRTUALENV")}
    env.update({"PIP_DISABLE_PIP_VERSION_CHECK": "1", "PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1"})
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)


def _load_yaml(path: Path):
    """Parsed YAML via PyYAML, or a system python3 that has it; None when neither is available."""
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        yaml = None
    if yaml is not None:
        return yaml.safe_load(text)
    for name in ("python3", "python"):
        exe = shutil.which(name)
        if not exe or Path(exe).resolve() == Path(sys.executable).resolve():
            continue
        code = ("import json, sys, yaml\n"
                "d = yaml.safe_load(open(sys.argv[1], encoding='utf-8'))\n"
                "print(json.dumps(d, default=str))")
        try:
            proc = subprocess.run([exe, "-I", "-c", code, str(path)], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        if "No module named 'yaml'" not in proc.stderr:
            raise AssertionError(f"{path.name} does not parse as YAML:\n{proc.stderr}")
    return None


def _triggers(doc: dict) -> dict:
    # YAML 1.1 reads the bare key ``on`` as boolean True (and json.dumps turns that into "true").
    for key in ("on", True, "true"):
        if key in doc:
            return doc[key]
    raise AssertionError(f"workflow has no 'on' trigger: {sorted(map(str, doc))}")


def _run_scripts(job: dict) -> list[str]:
    return [step["run"] for step in job.get("steps", []) if "run" in step]


def _uncommented(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


# ---------------------------------------------------------------------------------------------------
# Static metadata
# ---------------------------------------------------------------------------------------------------
class PyprojectMetadataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        cls.project = cls.data["project"]

    def test_version_is_single_sourced(self) -> None:
        self.assertNotIn("version", self.project, "the version must come from mode8.__version__ only")
        self.assertEqual(self.project.get("dynamic"), ["version"])
        self.assertEqual(self.data["tool"]["setuptools"]["dynamic"]["version"], {"attr": "mode8.__version__"})
        # setuptools resolves attr: statically (no import) only for a literal assignment; keep it that way.
        init = (PKG / "__init__.py").read_text(encoding="utf-8")
        m = re.search(r"^__version__(?:\s*:\s*str)?\s*=\s*[\"']([^\"']+)[\"']", init, re.M)
        self.assertIsNotNone(m, "mode8/__init__.py must assign __version__ a string literal")
        self.assertEqual(m.group(1), _version())

    def test_classifiers_keywords_license(self) -> None:
        classifiers = set(self.project["classifiers"])
        for v in ("3.11", "3.12", "3.13"):
            self.assertIn(f"Programming Language :: Python :: {v}", classifiers)
        self.assertIn("Topic :: Multimedia :: Graphics", classifiers)
        self.assertIn("Topic :: Games/Entertainment", classifiers)
        self.assertIn("Typing :: Typed", classifiers)
        # PEP 639: an SPDX expression replaces License :: classifiers (setuptools rejects both together).
        self.assertFalse([c for c in classifiers if c.startswith("License ::")])
        self.assertIn("AGPL-3.0-only", self.project["license"])
        for lic in self.project["license-files"]:
            self.assertTrue((ROOT / lic).is_file(), lic)
        self.assertTrue(self.project["keywords"])
        self.assertEqual(self.project["requires-python"], ">=3.11")
        self.assertEqual(self.project["scripts"], {"mode8": "mode8.cli:main"})
        for url in self.project.get("urls", {}).values():
            self.assertTrue(
                url.startswith("https://github.com/danexpo/mode8") or url.startswith("https://mode8.dev"),
                url,
            )

    def test_core_dependencies_stay_minimal(self) -> None:
        names = {re.split(r"[<>=!~ \[;]", d, maxsplit=1)[0].lower() for d in self.project["dependencies"]}
        self.assertEqual(names, {"pillow", "numpy"})
        extras = self.project["optional-dependencies"]
        self.assertTrue({"mcp", "studio", "all"} <= set(extras))
        self.assertEqual(set(extras["all"]), set(extras["mcp"]) | set(extras["studio"]))

    def test_package_data_globs_cover_the_data_files(self) -> None:
        globs = self.data["tool"]["setuptools"]["package-data"]["mode8"]
        for required in ("py.typed", "palettes/*.gpl", "palettes/LICENSE", "workflows/*.json", "studio/static/*",
                         "templates/godot4/*.gd", "templates/godot4/LICENSE"):
            self.assertIn(required, globs)
        for pattern in globs:
            if pattern != "py.typed":  # created alongside the public-API work; checked in the wheel
                self.assertTrue(_package_files(pattern), f"package-data glob {pattern!r} matches nothing")

    def test_godot_templates_live_in_the_package(self) -> None:
        self.assertFalse((ROOT / "templates").exists(), "templates/ moved to mode8/templates/")
        gd = sorted(p.name for p in (PKG / "templates" / "godot4").glob("*.gd"))
        # the 1.0 HUD/overlay scripts plus the starter player controllers (BC15: runnable starter projects)
        self.assertTrue({"art_overlay_template.gd", "nes_hud.gd"} <= set(gd), gd)
        self.assertTrue(any(n.startswith("starter_") for n in gd), gd)
        self.assertIn("MIT License", (PKG / "templates" / "godot4" / "LICENSE").read_text(encoding="utf-8"))

    def test_manifest_in(self) -> None:
        text = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        for needle in ("README.md", "LICENSE", "CHANGELOG.md", "SKILL.md", "mode8/templates/godot4",
                       "prune tests/conformance/node_modules", "prune .venv", "prune build"):
            self.assertIn(needle, text)


# ---------------------------------------------------------------------------------------------------
# Workflows
# ---------------------------------------------------------------------------------------------------
class WorkflowYamlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ci_text = CI_YML.read_text(encoding="utf-8")
        cls.release_text = RELEASE_YML.read_text(encoding="utf-8")
        cls.ci = _load_yaml(CI_YML)
        cls.release = _load_yaml(RELEASE_YML)

    def test_no_tabs(self) -> None:
        for name, text in (("ci.yml", self.ci_text), ("release.yml", self.release_text)):
            self.assertNotIn("\t", text, f"{name} contains a tab (invalid YAML indentation)")

    def test_ci_jobs(self) -> None:
        if self.ci is None:
            for job in REQUIRED_CI_JOBS:
                self.assertRegex(self.ci_text, rf"(?m)^  {job}:\s*$")
            return
        jobs = self.ci["jobs"]
        self.assertTrue(REQUIRED_CI_JOBS <= set(jobs), sorted(REQUIRED_CI_JOBS - set(jobs)))
        self.assertEqual(jobs["test"]["strategy"]["matrix"]["python-version"], ["3.11", "3.12", "3.13"])
        self.assertEqual(jobs["godot"]["env"]["GODOT_VERSION"], "4.4.1-stable")
        self.assertEqual(jobs["smoke"]["needs"], "package")
        trig = _triggers(self.ci)
        self.assertIn("push", trig)
        self.assertIn("pull_request", trig)

    def test_ci_references_moved_templates(self) -> None:
        self.assertIn("mode8/templates/godot4/*.gd", self.ci_text)
        # Repo-relative paths must use the new location (package-relative "templates/godot4" lookups are fine).
        stale = re.findall(r"(?m)^.*(?<![\w/\"'])templates/godot4.*$", self.ci_text)
        self.assertEqual(stale, [], "ci.yml still points at the old top-level templates/ directory")

    def test_ci_package_and_smoke_steps(self) -> None:
        if self.ci is None:
            scripts = self.ci_text
        else:
            scripts = "\n".join(_run_scripts(self.ci["jobs"]["package"]) + _run_scripts(self.ci["jobs"]["smoke"]))
        for needle in ("python -m build --sdist --wheel", "twine check", "mode8 --version", "mode8 schema",
                       "mode8 init game --template platformer", "mode8 export", "--quality",
                       "studio game --no-browser", "Traceback"):
            self.assertIn(needle, scripts)

    def test_release_workflow(self) -> None:
        body = _uncommented(self.release_text)
        self.assertNotIn("secrets.", body, "PyPI publishing stays manual: no secrets in release.yml")
        self.assertNotIn("pypi-publish", body)
        self.assertNotIn("twine upload", body)
        if self.release is None:
            self.assertRegex(self.release_text, r"tags:\s*\[\s*\"v\*\"\s*\]")
            return
        self.assertEqual(_triggers(self.release), {"push": {"tags": ["v*"]}})
        scripts = "\n".join(s for job in self.release["jobs"].values() for s in _run_scripts(job))
        for needle in ("python -m build --sdist --wheel", "twine check", "gh release", "GITHUB_REF_NAME"):
            self.assertIn(needle, scripts)
        uses = [step.get("uses", "") for job in self.release["jobs"].values() for step in job["steps"]]
        self.assertTrue(any(u.startswith("actions/upload-artifact@") for u in uses))


# ---------------------------------------------------------------------------------------------------
# Built distributions
# ---------------------------------------------------------------------------------------------------
class BuiltDistributionTest(unittest.TestCase):
    tmp: tempfile.TemporaryDirectory
    wheel: Path
    sdist: Path | None

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="mode8-pkg-")
        base = Path(cls.tmp.name)
        src, out = base / "src", base / "dist"
        src.mkdir()
        for name in SOURCE_ENTRIES:
            path = ROOT / name
            if path.is_dir():
                shutil.copytree(path, src / name, ignore=COPY_IGNORE)
            elif path.is_file():
                shutil.copy2(path, src / name)
        if _have_build_frontend():
            cmd = [sys.executable, "-m", "build", "--sdist", "--wheel", "--outdir", str(out), str(src)]
        else:
            cmd = [sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(out), str(src)]
        try:
            proc = _run(cmd, cwd=base)
        except (OSError, subprocess.TimeoutExpired) as exc:
            cls.tmp.cleanup()
            raise unittest.SkipTest(f"could not run the build frontend: {exc}")
        log = proc.stdout + proc.stderr
        if proc.returncode != 0:
            cls.tmp.cleanup()
            if any(marker in log for marker in OFFLINE_MARKERS) or "No module named pip" in log:
                raise unittest.SkipTest("cannot build offline (isolated build env needs setuptools from an index)")
            raise AssertionError(f"building the distributions failed:\n$ {' '.join(cmd)}\n{log[-4000:]}")
        wheels = sorted(out.glob("mode8-*.whl"))
        sdists = sorted(out.glob("mode8-*.tar.gz"))
        if len(wheels) != 1:
            cls.tmp.cleanup()
            raise AssertionError(f"expected one mode8 wheel, got {wheels}\n{log[-2000:]}")
        cls.wheel = wheels[0]
        cls.sdist = sdists[0] if sdists else None
        with zipfile.ZipFile(cls.wheel) as zf:
            cls.names = set(zf.namelist())
            meta_name = next(n for n in cls.names if n.endswith(".dist-info/METADATA"))
            cls.metadata = zf.read(meta_name).decode("utf-8")
            ep_name = next(n for n in cls.names if n.endswith(".dist-info/entry_points.txt"))
            cls.entry_points = zf.read(ep_name).decode("utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _meta(self, field: str) -> list[str]:
        head = self.metadata.split("\n\n", 1)[0]
        return [line.split(": ", 1)[1] for line in head.splitlines() if line.startswith(f"{field}: ")]

    def test_wheel_version_matches_package(self) -> None:
        version = _version()
        self.assertEqual(self.wheel.name.split("-")[1], version)
        self.assertEqual(self._meta("Version"), [version])
        self.assertEqual(self._meta("Requires-Python"), [">=3.11"])
        self.assertTrue(self._meta("License-Expression"))
        self.assertIn("mode8 = mode8.cli:main", self.entry_points)

    def test_wheel_ships_package_data(self) -> None:
        expected = {
            "palettes": _package_files("palettes/*.gpl"),
            "workflows": _package_files("workflows/*.json"),
            "studio static": _package_files("studio/static/*", "studio/static/**/*"),
            "godot templates": _package_files("templates/godot4/*.gd", "templates/godot4/LICENSE"),
        }
        for label, files in expected.items():
            self.assertTrue(files, f"no source files for {label}")
            missing = [f for f in files if f not in self.names]
            self.assertEqual(missing, [], f"wheel is missing {label}")
        for name in ("mode8/py.typed", "mode8/studio/static/index.html", "mode8/studio/static/studio.js",
                     "mode8/studio/static/studio.css", "mode8/templates/godot4/nes_hud.gd",
                     "mode8/templates/godot4/art_overlay_template.gd", "mode8/templates/godot4/LICENSE",
                     "mode8/palettes/LICENSE"):
            self.assertIn(name, self.names)

    def test_wheel_has_no_junk(self) -> None:
        junk = sorted(n for n in self.names if "__pycache__" in n or n.endswith((".pyc", ".pyo"))
                      or not (n.startswith("mode8/") or ".dist-info/" in n))
        self.assertEqual(junk, [])

    def test_sdist_contents(self) -> None:
        if self.sdist is None:
            self.skipTest("the `build` frontend is not installed; pip only builds the wheel")
        with tarfile.open(self.sdist) as tf:
            names = {n.split("/", 1)[1] for n in tf.getnames() if "/" in n}
        for name in ("README.md", "LICENSE", "CHANGELOG.md", "SKILL.md", "MANIFEST.in", "pyproject.toml",
                     "PKG-INFO", "mode8/__init__.py", "mode8/py.typed", "mode8/templates/godot4/nes_hud.gd",
                     "mode8/templates/godot4/LICENSE", "mode8/studio/static/studio.js",
                     "tests/test_packaging.py", "mode8/palettes/LICENSE", "docs/CONTRACT.md",
                     "tests/godot/starter_check.gd", "tests/godot/golden/starter_platformer.png"):
            self.assertIn(name, names)
        # artkit/ is gone (BC12); the 4 MB generation-quality calibration renders stay out of the sdist.
        bad = sorted(n for n in names if "node_modules" in n or "__pycache__" in n or n.endswith(".pyc")
                     or n.startswith((".venv/", "venv/", "build/", "dist/", ".github/", "docs/images/",
                                      "artkit/", "tests/quality/")))
        self.assertEqual(bad, [])

    def test_installed_wheel_runs(self) -> None:
        env_dir = Path(self.tmp.name) / "venv"
        try:
            venv.create(env_dir, with_pip=True, clear=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            self.skipTest(f"cannot create a venv with pip here: {exc}")
        bindir = env_dir / ("Scripts" if os.name == "nt" else "bin")
        py = bindir / ("python.exe" if os.name == "nt" else "python")
        purelib = Path(_run([str(py), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                            cwd=env_dir).stdout.strip())
        # Borrow pillow/numpy from this interpreter instead of the network; appended after the venv's own
        # site-packages, so the freshly installed wheel wins over any editable checkout of mode8.
        parent = dict.fromkeys([*site.getsitepackages(), site.getusersitepackages(),
                                sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"]])
        (purelib / "_mode8_test_parent.pth").write_text("\n".join(p for p in parent if os.path.isdir(p)) + "\n",
                                                       encoding="utf-8")
        proc = _run([str(py), "-m", "pip", "install", "--no-deps", "--no-index", str(self.wheel)], cwd=env_dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        work = Path(self.tmp.name) / "work"
        work.mkdir(exist_ok=True)
        script = bindir / ("mode8.exe" if os.name == "nt" else "mode8")
        proc = _run([str(script), "--version"], cwd=work, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), f"mode8 {_version()}")

        probe = ("import json, mode8, importlib.resources as r\n"
                 "pkg = r.files('mode8')\n"
                 "print(json.dumps({'file': mode8.__file__, 'version': mode8.__version__,\n"
                 "  'typed': (pkg / 'py.typed').is_file(),\n"
                 "  'gd': sorted(p.name for p in (pkg / 'templates' / 'godot4').iterdir()),\n"
                 "  'static': (pkg / 'studio' / 'static' / 'index.html').is_file()}))")
        proc = _run([str(py), "-c", probe], cwd=work, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        info = json.loads(proc.stdout)
        self.assertTrue(Path(info["file"]).resolve().is_relative_to(env_dir.resolve()),
                        f"imported mode8 from {info['file']}, not the installed wheel")
        self.assertEqual(info["version"], _version())
        self.assertTrue(info["typed"])
        self.assertTrue(info["static"])
        # the wheel ships exactly the source tree's Godot templates (+ their MIT LICENSE)
        self.assertEqual(info["gd"], sorted(p.name for p in (PKG / "templates" / "godot4").iterdir()
                                            if p.is_file() and "__pycache__" not in p.name))
        self.assertIn("LICENSE", info["gd"])


if __name__ == "__main__":
    unittest.main()
