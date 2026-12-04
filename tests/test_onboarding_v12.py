"""Tests for v1.2.0 onboarding & NUX improvements:

* Zero-config `mode8 setup` ComfyUI directory auto-detection + OS-aware quoting in `mode8 doctor`.
* Bundled `SKILL.md` + `mode8 skill` CLI (`--install`, `--global`, `--mcp-config`, `--print`).
* Studio onboarding routes (`POST /api/assets/import` PNG + layered `.aseprite`, `POST /api/project/starter`).
"""
from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import cli, doctor, skill
from mode8.aseprite import write_aseprite
from mode8.errors import InputError
from mode8.project import init_project

try:
    from starlette.testclient import TestClient
    from mode8.studio.app import create_app

    HAS_STUDIO = True
except ImportError:  # pragma: no cover
    HAS_STUDIO = False

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(*argv: str) -> tuple[int, dict]:
    buf = io.StringIO()
    err = io.StringIO()
    with mock.patch("sys.stdout", buf), mock.patch("sys.stderr", err):
        code = cli.main(["--json", *argv])
    return code, json.loads(buf.getvalue())


class TestSetupAutoDetectAndQuoting(unittest.TestCase):
    def test_detect_comfy_dir_prefers_running_then_env_then_standard_os_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            desktop_comfy = home / "Documents" / "ComfyUI"
            (desktop_comfy / "models").mkdir(parents=True)
            env_comfy = root / "env_comfy"
            (env_comfy / "models").mkdir(parents=True)

            with mock.patch.object(doctor, "_local_comfy_dir", return_value=str(root / "running_comfy")):
                found, src = doctor.detect_comfy_dir()
                self.assertEqual(found, str(root / "running_comfy"))
                self.assertEqual(src, "running")

            with mock.patch.object(doctor, "_local_comfy_dir", return_value=None), \
                 mock.patch.dict(os.environ, {"MODE8_COMFY_DIR": str(env_comfy)}, clear=False):
                found, src = doctor.detect_comfy_dir()
                self.assertEqual(found, str(env_comfy))
                self.assertEqual(src, "env")

            clean_env = {k: v for k, v in os.environ.items() if k not in ("MODE8_COMFY_DIR", "COMFY_DIR")}
            with mock.patch.object(doctor, "_local_comfy_dir", return_value=None), \
                 mock.patch.dict(os.environ, clean_env, clear=True), \
                 mock.patch("os.path.expanduser", side_effect=lambda p: str(home) + p[1:] if p.startswith("~") else p):
                found, src = doctor.detect_comfy_dir()
                self.assertEqual(found, str(desktop_comfy))
                self.assertEqual(src, "detected")

    def test_setup_models_without_comfy_dir_auto_detects_or_raises_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            comfy = Path(td) / "ComfyUI"
            (comfy / "models").mkdir(parents=True)
            with mock.patch.object(doctor, "detect_comfy_dir", return_value=(str(comfy), "detected")):
                rep = doctor.setup_models(None, preset="kleinedit", dry_run=True)
                self.assertTrue(rep["pass"])
                self.assertEqual(rep["comfy_dir"], str(comfy))
                self.assertEqual(rep["comfy_dir_source"], "detected")

            with mock.patch.object(doctor, "detect_comfy_dir", return_value=(None, None)):
                with self.assertRaises(InputError) as ctx:
                    doctor.setup_models(None, preset="kleinedit", dry_run=True)
                self.assertEqual(ctx.exception.extra.get("param"), "comfy_dir")
                self.assertIn("ComfyUI", ctx.exception.extra.get("hint", ""))

    def test_shell_quote_is_os_aware(self) -> None:
        with mock.patch("platform.system", return_value="Windows"):
            self.assertEqual(doctor._shell_quote(r"C:\Users\Dan\Documents\ComfyUI"), r"C:\Users\Dan\Documents\ComfyUI")
            self.assertEqual(
                doctor._shell_quote(r"C:\Users\Dan Expo\Documents\ComfyUI"),
                r'"C:\Users\Dan Expo\Documents\ComfyUI"',
            )
        with mock.patch("platform.system", return_value="Linux"):
            self.assertEqual(doctor._shell_quote("/home/user/My ComfyUI"), "'/home/user/My ComfyUI'")


class TestBundledSkillCli(unittest.TestCase):
    def test_bundled_skill_matches_repo_root_skill_files(self) -> None:
        data_dir = REPO_ROOT / "mode8" / "data"
        self.assertEqual((data_dir / "SKILL.md").read_bytes(), (REPO_ROOT / "SKILL.md").read_bytes())
        for name in ("cli.md", "mcp.md", "recipes.md"):
            self.assertEqual(
                (data_dir / "skill" / name).read_bytes(),
                (REPO_ROOT / "skill" / name).read_bytes(),
                f"mode8/data/skill/{name} drifted from skill/{name}",
            )

    def test_skill_install_all_project_targets_and_global_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for target, expected in [
                ("claude", ".claude/skills/mode8/SKILL.md"),
                ("codex", ".agents/skills/mode8/SKILL.md"),
                ("opencode", ".agents/skills/mode8/SKILL.md"),
                ("pi", ".agents/skills/mode8/SKILL.md"),
                ("cursor", ".cursor/rules/mode8.mdc"),
                ("project", "SKILL.md"),
            ]:
                proj = root / target
                code, doc = _run_cli("skill", "--install", target, "--dir", str(proj))
                self.assertEqual(code, 0, doc)
                self.assertTrue(doc["ok"])
                self.assertEqual(doc["target"], target)
                self.assertTrue((proj / expected).is_file(), f"missing {expected}")
                if target == "cursor":
                    self.assertIn("alwaysApply: false", (proj / expected).read_text(encoding="utf-8"))
                else:
                    self.assertTrue((proj / Path(expected).parent / "skill" / "cli.md").is_file())

            # --global rejected on project-only targets and without --install
            code, doc = _run_cli("skill", "--install", "cursor", "--global")
            self.assertEqual(code, 2)
            self.assertEqual(doc["error"]["param"], "global_install")

            code, doc = _run_cli("skill", "--global")
            self.assertEqual(code, 2)
            self.assertEqual(doc["error"]["param"], "global_install")

    def test_skill_mcp_config_and_print(self) -> None:
        code, doc = _run_cli("skill", "--mcp-config", "all")
        self.assertEqual(code, 0, doc)
        self.assertTrue({"claude", "codex", "cursor", "mcp-json"} <= set(doc["configs"]))
        self.assertEqual(doc["configs"]["mcp-json"]["json"]["mcpServers"]["mode8"]["args"], ["mcp"])

        code, doc = _run_cli("skill", "--print")
        self.assertEqual(code, 0, doc)
        self.assertIn("Mode 8", doc["content"])

        code, doc = _run_cli("skill", "--print", "--mcp-config", "claude")
        self.assertEqual(code, 2)


@unittest.skipUnless(HAS_STUDIO, "needs studio extra")
class TestStudioOnboardingRoutes(unittest.TestCase):
    def _client(self, root: Path):
        token = "test-tok-123"
        app = create_app(root, allowed_hosts=["testserver"], token=token, enable_watcher=False)
        return app, TestClient(app, raise_server_exceptions=False), {"X-Mode8-Token": token}

    def test_import_png_and_layered_aseprite_and_starter_pack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            init_project(root, name="nux")
            app, client, headers = self._client(root)
            try:
                # 1. Drop a PNG
                buf = io.BytesIO()
                im = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
                for y in range(2, 14):
                    for x in range(2, 14):
                        im.putpixel((x, y), (220, 60, 60, 255))
                im.save(buf, "PNG")
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                r = client.post("/api/assets/import", headers=headers, json={"filename": "My Hero!.png", "data_b64": b64})
                self.assertEqual(r.status_code, 201, r.text)
                body = r.json()
                self.assertEqual(body["name"], "My_Hero")
                self.assertEqual(body["asset"]["size"], [16, 16])

                # Duplicate filename auto-suffixes cleanly
                r2 = client.post("/api/assets/import", headers=headers, json={"filename": "My Hero!.png", "data_b64": b64})
                self.assertEqual(r2.status_code, 201, r2.text)
                self.assertEqual(r2.json()["name"], "My_Hero_2")

                # 2. Drop a layered .aseprite
                ase_path = Path(td) / "layered.aseprite"
                layer_a = Image.new("RGBA", (12, 12), (40, 80, 200, 255))
                layer_b = Image.new("RGBA", (12, 12), (0, 0, 0, 0))
                layer_b.putpixel((5, 5), (240, 200, 40, 255))
                write_aseprite(
                    str(ase_path),
                    {"idle": layer_a},
                    layers=[
                        {"name": "Base", "visible": True, "opacity": 255, "frames": {"idle": layer_a}},
                        {"name": "Spark", "visible": True, "opacity": 255, "frames": {"idle": layer_b}},
                    ],
                )
                r3 = client.post("/api/assets/import", headers=headers, json={
                    "filename": "layered.aseprite",
                    "data_b64": base64.b64encode(ase_path.read_bytes()).decode("ascii"),
                })
                self.assertEqual(r3.status_code, 201, r3.text)
                self.assertEqual(r3.json()["name"], "layered")

                # Unsupported file type returns 400 InputError
                r_bad = client.post("/api/assets/import", headers=headers, json={"filename": "notes.txt", "data_b64": b64})
                self.assertEqual(r_bad.status_code, 400)

                # 3. Load starter pack into project
                r_st = client.post("/api/project/starter", headers=headers, json={"template": "topdown"})
                self.assertEqual(r_st.status_code, 200, r_st.text)
                st_doc = r_st.json()
                self.assertEqual(st_doc["template"], "topdown")
                self.assertGreater(st_doc["asset_count"], 5)
                self.assertIn("hero", st_doc["assets"])
                self.assertEqual(st_doc["default_asset"], "hero")

                # Invalid starter template returns 400 InputError
                r_bad_st = client.post("/api/project/starter", headers=headers, json={"template": "bogus"})
                self.assertEqual(r_bad_st.status_code, 400)
            finally:
                app.state.studio.jobs.shutdown(wait=True)
                client.close()


if __name__ == "__main__":
    unittest.main()
