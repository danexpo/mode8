"""The stable v1 Python API: `mode8.__all__`, lazy loading, exit codes and the py.typed marker."""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

import mode8
from mode8 import exitcodes

REPO_ROOT = Path(__file__).resolve().parent.parent

PUBLIC_API = {
    "pixelize_image": "mode8.pixelize",
    # round 1 quality push: the grid-aware pixelizer `mode8 pixelize` / gen run, the shaded draft blockouts,
    # drafts from a concept image, and the palette material ramps (`#ramp` metadata)
    "pixelize_render": "mode8.pixelize",
    "make_draft_image": "mode8.drafts",
    "make_draft_from_image": "mode8.drafts",
    "ramp": "mode8.ramps",
    "palette_ramps": "mode8.ramps",
    "lint_image": "mode8.lint",
    "check_quality": "mode8.quality",
    "animate_image": "mode8.anim",
    "generate_tile_image": "mode8.tile",
    "generate_fx": "mode8.fx",
    "export_sprites": "mode8.export",
    "generate_lighting_maps": "mode8.maps",
    "recolor_sprites": "mode8.recolor",
    "generate_ui": "mode8.ui",
    "export_font": "mode8.font",
    "scaffold_project": "mode8.starters",
    "import_to_project": "mode8.importer",
    "read_aseprite": "mode8.aseprite",
    "write_aseprite": "mode8.aseprite",
    "Mode8Project": "mode8.project",
    "init_project": "mode8.project",
    "InputError": "mode8.errors",
    "AssetExistsError": "mode8.errors",
    "ConflictError": "mode8.errors",
    "LayeredAssetError": "mode8.errors",
    "NotFoundError": "mode8.errors",
    "NothingToRedoError": "mode8.errors",
    "NothingToUndoError": "mode8.errors",
    "ProjectVersionError": "mode8.errors",
}

OPTIONAL_EXTRAS = ("mcp", "starlette", "uvicorn")


def _run_python(code: str) -> dict:
    proc = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise AssertionError(f"subprocess failed ({proc.returncode}):\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestPublicApi(unittest.TestCase):
    def test_all_is_the_documented_list(self) -> None:
        self.assertEqual(set(mode8.__all__), set(PUBLIC_API) | {"__version__"})
        self.assertEqual(list(mode8.__all__), sorted(mode8.__all__))
        self.assertEqual(len(mode8.__all__), len(set(mode8.__all__)))

    def test_each_name_resolves_to_its_module_object(self) -> None:
        for name, module in PUBLIC_API.items():
            with self.subTest(name=name):
                obj = getattr(mode8, name)
                self.assertIs(obj, getattr(importlib.import_module(module), name))
                self.assertTrue(callable(obj))
        self.assertTrue(issubclass(mode8.InputError, ValueError))
        self.assertTrue(issubclass(mode8.ProjectVersionError, ValueError))
        self.assertTrue(issubclass(mode8.LayeredAssetError, ValueError))
        self.assertTrue(issubclass(mode8.ConflictError, Exception))

    def test_dir_lists_public_names_and_unknown_names_raise(self) -> None:
        listing = dir(mode8)
        for name in mode8.__all__:
            self.assertIn(name, listing)
        with self.assertRaises(AttributeError):
            mode8.definitely_not_public  # noqa: B018
        with self.assertRaises(ImportError):
            exec("from mode8 import definitely_not_public", {})

    def test_star_import(self) -> None:
        ns: dict = {}
        exec("from mode8 import *", ns)
        for name in mode8.__all__:
            self.assertIn(name, ns)

    def test_version_is_a_plain_string(self) -> None:
        self.assertIsInstance(mode8.__version__, str)
        self.assertRegex(mode8.__version__, r"^\d+\.\d+\.\d+")

    def test_import_is_light_and_never_loads_optional_extras(self) -> None:
        code = (
            "import json, sys\n"
            "import mode8\n"
            "light = sorted(m for m in sys.modules if m.startswith('mode8.') or m in ('numpy', 'PIL'))\n"
            "names = {n: type(getattr(mode8, n)).__name__ for n in mode8.__all__}\n"
            f"extras = sorted(m for m in sys.modules if m.split('.')[0] in {OPTIONAL_EXTRAS!r})\n"
            "print(json.dumps({'light': light, 'extras': extras, 'names': names}))\n"
        )
        res = _run_python(code)
        self.assertEqual(res["light"], [], "import mode8 must not import submodules, NumPy or Pillow")
        self.assertEqual(res["extras"], [], "the public API must not import mcp / starlette / uvicorn")
        self.assertEqual(set(res["names"]), set(mode8.__all__))

    def test_py_typed_marker_ships_in_the_package(self) -> None:
        self.assertTrue((Path(mode8.__file__).parent / "py.typed").is_file())


class TestExitCodes(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual((exitcodes.OK, exitcodes.CHECK_FAILED, exitcodes.USAGE, exitcodes.RUNTIME), (0, 1, 2, 3))
        self.assertEqual(exitcodes.EXIT_CODES, {"OK": 0, "CHECK_FAILED": 1, "USAGE": 2, "RUNTIME": 3})
        self.assertEqual(set(exitcodes.DESCRIPTIONS), set(exitcodes.EXIT_CODES))


if __name__ == "__main__":
    unittest.main()
