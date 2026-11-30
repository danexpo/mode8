"""Round 2, T9 wave A: CLI and MCP items that need no other track.

- T9-8: MCP tools ``mode8_autotile`` and ``mode8_inpaint``; the live progress line of ``gen`` on a terminal
  (redrawn at least every 2 s, sampler steps, one line per finished candidate); ``-q`` / ``--quiet``;
  ``mode8 list formats``; one resolver for the ComfyUI address (``mode8.project.comfy_url_setting``).
- T9-9: the human output is byte-stable with ``MODE8_WIDTH`` and ``NO_COLOR`` (manual transcripts).

The GPU is never needed: a local HTTP server stands in for ComfyUI and streams sampler steps over ``/ws``.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import shlex
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from timeouts import TimeLimitMixin  # noqa: E402
from mode8 import cli, mcp_server, project  # noqa: E402
from mode8.errors import InputError  # noqa: E402
from mode8.humanize import Ctx, Progress, Style, gen_progress_callback, output_width, render_report  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
PALETTE = str(ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")
CLOSED = "http://127.0.0.1:9"


def run(*argv: str, cwd: str | os.PathLike | None = None, env: dict | None = None) -> tuple[int, str, str]:
    """`mode8 argv` in-process (stdout / stderr captured, never a terminal)."""
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    try:
        if cwd is not None:
            os.chdir(cwd)
        with mock.patch.dict(os.environ, env or {}, clear=False), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                code = cli.main([str(a) for a in argv])
            except SystemExit as exc:
                code = int(exc.code or 0)
    finally:
        os.chdir(old)
    return code, out.getvalue(), err.getvalue()


def sandbox_env(home: str, **extra: str) -> dict:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": home, "PYTHONPATH": str(ROOT), "LANG": "C.UTF-8",
           "COMFY_URL": CLOSED, "TZ": "UTC"}
    env.update(extra)
    return env


class _Tmp(TimeLimitMixin, unittest.TestCase):
    time_limit = 240

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        env = {k: v for k, v in os.environ.items()
               if k not in ("MODE8_FORMAT", "COMFY_URL", "MODE8_WIDTH", "COLUMNS", "MODE8_COMFY_START", "NO_COLOR")}
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()


# ----------------------------------------------------------------------------- a ComfyUI that streams steps

class StepComfy:
    """ComfyUI stand-in: /system_stats /object_info /upload/image /prompt /queue /history /view, and /ws, which
    streams ``execution_start``, ``executing`` and sampler ``progress`` messages while a prompt "renders"."""

    def __init__(self, steps: int = 6, step_s: float = 0.4, load_s: float = 0.6) -> None:
        self.steps, self.step_s, self.load_s = steps, step_s, load_s
        self.lock = threading.Lock()
        self.uploads: dict[str, bytes] = {}
        self.prompts: dict[str, dict] = {}
        self.order: list[str] = []
        self.done: set[str] = set()
        self.sockets: list = []
        self.closed = threading.Event()
        mc = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a) -> None:
                pass

            def _send(self, body: bytes, ctype: str = "application/json", code: int = 200) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj) -> None:
                self._send(json.dumps(obj).encode())

            def do_GET(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                if url.path == "/ws":
                    key = self.headers.get("Sec-WebSocket-Key", "")
                    accept = base64.b64encode(hashlib.sha1(
                        (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
                    self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                    self.wfile.flush()
                    with mc.lock:
                        mc.sockets.append(self.wfile)
                    mc.closed.wait(60)
                    return
                if url.path == "/system_stats":
                    return self._json({"system": {"comfyui_version": "0.0-mock"}, "devices": [{"name": "mock-gpu"}]})
                if url.path == "/object_info":
                    return self._json({})
                if url.path == "/queue":
                    with mc.lock:
                        running = [p for p in mc.order if p not in mc.done][:1]
                    return self._json({"queue_running": [[0, p] for p in running], "queue_pending": []})
                if url.path.startswith("/history/"):
                    pid = url.path.rsplit("/", 1)[-1]
                    with mc.lock:
                        done = pid in mc.done
                    if not done:
                        return self._json({})
                    return self._json({pid: {"status": {"status_str": "success"}, "outputs": {"save": {"images": [
                        {"filename": f"{pid}.png", "subfolder": "", "type": "output"}]}}}})
                if url.path == "/view":
                    pid = urllib.parse.parse_qs(url.query)["filename"][0][:-4]
                    return self._send(mc.render(mc.prompts[pid]), "image/png")
                return self._send(b"{}", code=404)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/upload/image":
                    start = body.index(b"\r\n\r\n") + 4
                    end = body.index(b"\r\n--", start)
                    with mc.lock:
                        name = f"upload_{len(mc.uploads)}.png"
                        mc.uploads[name] = body[start:end]
                    return self._json({"name": name, "subfolder": "", "type": "input"})
                if self.path == "/prompt":
                    graph = json.loads(body)["prompt"]
                    with mc.lock:
                        pid = f"p{len(mc.prompts)}"
                        mc.prompts[pid] = graph
                        mc.order.append(pid)
                    threading.Thread(target=mc._render, args=(pid,), daemon=True).start()
                    return self._json({"prompt_id": pid, "number": len(mc.prompts)})
                if self.path in ("/queue", "/free", "/interrupt"):
                    return self._json({})
                return self._send(b"{}", code=404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _push(self, msg: dict) -> None:
        data = json.dumps(msg).encode()
        frame = bytes([0x81]) + (bytes([len(data)]) if len(data) < 126 else bytes([126]) + struct.pack(">H", len(data)))
        with self.lock:
            for w in list(self.sockets):
                try:
                    w.write(frame + data)
                    w.flush()
                except OSError:
                    self.sockets.remove(w)

    def _render(self, pid: str) -> None:
        self._push({"type": "execution_start", "data": {"prompt_id": pid}})
        time.sleep(self.load_s)
        for k in range(1, self.steps + 1):
            self._push({"type": "executing", "data": {"prompt_id": pid, "node": "sample"}})
            self._push({"type": "progress", "data": {"prompt_id": pid, "value": k, "max": self.steps}})
            time.sleep(self.step_s)
        self._push({"type": "executing", "data": {"prompt_id": pid, "node": "decode"}})
        with self.lock:
            self.done.add(pid)

    def render(self, graph: dict) -> bytes:
        """Echo the uploaded draft (draft presets); a flat red canvas for text-to-image."""
        images = [n["inputs"]["image"] for n in graph.values() if n["class_type"] == "LoadImage"]
        if images:
            return self.uploads[images[0]]
        latent = next(n for n in graph.values() if n["class_type"].startswith("Empty"))
        buf = io.BytesIO()
        Image.new("RGB", (latent["inputs"]["width"], latent["inputs"]["height"]), (224, 48, 40)).save(buf, "PNG")
        return buf.getvalue()

    def close(self) -> None:
        self.closed.set()
        self.server.shutdown()
        self.server.server_close()


def run_pty(argv: list[str], cwd: str | os.PathLike, env: dict, cols: int = 100,
            timeout: float = 180) -> tuple[int, list[tuple[float, str]]]:
    """Run `python -m mode8.cli argv` on a pseudo-terminal `cols` wide; (exit, [(seconds, chunk), ...])."""
    if os.name != "posix":
        raise unittest.SkipTest("needs a POSIX pseudo-terminal")
    import fcntl
    import pty
    import select
    import termios

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, cols, 0, 0))
    proc = subprocess.Popen([PY, "-m", "mode8.cli", *argv], cwd=cwd, stdin=subprocess.DEVNULL, stdout=slave,
                            stderr=slave, env=env, close_fds=True)
    os.close(slave)
    t0 = time.monotonic()
    chunks: list[tuple[float, str]] = []
    while time.monotonic() - t0 < timeout:
        r, _, _ = select.select([master], [], [], 0.1)
        if r:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            chunks.append((time.monotonic() - t0, data.decode("utf-8", "replace")))
        elif proc.poll() is not None:
            break
    proc.wait(timeout=10)
    os.close(master)
    return proc.returncode, chunks


def screen(text: str) -> list[str]:
    """What a terminal shows after `text`: ``\\r`` returns to column 0, ``\\n`` starts a line, text overwrites."""
    rows, row, col = [], [], 0
    for ch in text:
        if ch == "\r":
            col = 0
        elif ch == "\n":
            rows.append("".join(row).rstrip())
            row, col = [], 0
        else:
            if col < len(row):
                row[col] = ch
            else:
                row.append(ch)
            col += 1
    rows.append("".join(row).rstrip())
    return rows


# ------------------------------------------------------------------------------- T9-8: comfy_url resolver

class TestComfyUrlResolver(_Tmp):
    def _project(self, url: str | None) -> Path:
        root = self.dir / "proj"
        project.init_project(root)
        cfg = root / "mode8.toml"
        text = cfg.read_text(encoding="utf-8")
        lines = [ln for ln in text.splitlines() if not ln.startswith("comfy_url")]
        if url is not None:
            lines.append(f'comfy_url = "{url}"')
        cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
        (root / "sub").mkdir(exist_ok=True)
        return root

    def test_order_and_sources(self) -> None:
        root = self._project("http://10.0.0.5:8188/")
        outside = self.dir / "outside"
        outside.mkdir()
        rows = [  # (argument, env, start, url, source)
            (None, None, outside, project.DEFAULT_COMFY_URL, "default"),
            (None, None, root / "sub", "http://10.0.0.5:8188", "project"),
            (None, "http://10.0.0.6:8188", root / "sub", "http://10.0.0.6:8188", "env"),
            ("http://10.0.0.7:8188/", "http://10.0.0.6:8188", root / "sub", "http://10.0.0.7:8188", "argument"),
            (None, "  ", root, "http://10.0.0.5:8188", "project"),  # a blank COMFY_URL is unset
        ]
        for arg, env, start, url, source in rows:
            with self.subTest(arg=arg, env=env, start=start):
                environ = {} if env is None else {"COMFY_URL": env}
                got = project.comfy_url_setting(arg, start=start, environ=environ)
                self.assertEqual((got["url"], got["source"]), (url, source))
                self.assertEqual(got["config"], str(root / "mode8.toml") if source == "project" else None)
                self.assertIn(source, project.COMFY_URL_SOURCES)

    def test_a_bad_value_names_where_it_came_from(self) -> None:
        root = self._project("localhost:8188")
        rows = [  # (argument, env, start, needle in the message, suggestion)
            ("ftp://x", None, self.dir, "comfy_url", None),
            ("127.0.0.1:8188", None, self.dir, "comfy_url", "http://127.0.0.1:8188"),
            (None, "localhost:9000", self.dir, "COMFY_URL", "http://localhost:9000"),
            (None, None, root / "sub", "comfy_url in " + str(root / "mode8.toml"), "http://localhost:8188"),
        ]
        for arg, env, start, needle, sugg in rows:
            with self.subTest(arg=arg, env=env), self.assertRaises(InputError) as cm:
                project.comfy_url_setting(arg, start=start, environ={} if env is None else {"COMFY_URL": env})
            self.assertEqual(cm.exception.extra.get("param"), "comfy_url")
            self.assertIn(needle, str(cm.exception))
            if sugg:
                self.assertEqual(cm.exception.extra.get("suggestions"), [sugg])

    def test_init_validates_and_writes_the_default(self) -> None:
        cfg = project.init_project(self.dir / "a")
        self.assertEqual(cfg["comfy_url"], project.DEFAULT_COMFY_URL)
        with self.assertRaises(InputError):
            project.init_project(self.dir / "b", comfy_url="localhost:8188")
        self.assertFalse((self.dir / "b" / "mode8.toml").exists())
        code, out, _ = run("init", "c", "--comfy-url", "localhost:8188", cwd=self.dir)
        self.assertEqual(code, 2, out)
        self.assertEqual(json.loads(out)["error"]["param"], "comfy_url")

    def test_comfy_start_resolver(self) -> None:
        root = self._project(None)
        with open(root / "mode8.toml", "a", encoding="utf-8") as fh:
            fh.write('comfy_start = "systemctl --user start comfyui"\n')
        self.assertEqual(project.resolve_comfy_start(root, environ={}), "systemctl --user start comfyui")
        self.assertEqual(project.resolve_comfy_start(root, environ={"MODE8_COMFY_START": "x"}), "x")
        self.assertIsNone(project.resolve_comfy_start(self.dir, environ={}))
        self.assertEqual(project.project_defaults(root)["comfy_start"], "systemctl --user start comfyui")

    def test_every_front_end_uses_it(self) -> None:
        root = self._project("http://127.0.0.1:1")
        # doctor (CLI and MCP) reports the URL and where it came from
        code, out, _ = run("doctor", "--json", cwd=root / "sub")
        doc = json.loads(out)
        self.assertEqual(code, 1, doc)
        self.assertEqual((doc["comfy_url"], doc["comfy_url_source"]), ("http://127.0.0.1:1", "project"))
        code, out, _ = run("doctor", "--json", cwd=root, env={"COMFY_URL": CLOSED})
        self.assertEqual(json.loads(out)["comfy_url_source"], "env")
        code, _, err = run("doctor", "--human", cwd=root, env={"COMFY_URL": CLOSED})
        self.assertIn("from COMFY_URL", err + _)
        # gen / inpaint resolve it before ComfyUI is contacted: a bad COMFY_URL is a usage error (exit 2)
        d = self.dir / "d.png"
        Image.new("RGBA", (8, 8), (200, 30, 30, 255)).save(d)
        for argv in (["gen", "x", "--draft", d, "--out", self.dir / "o.png", "--n", "1"],
                     ["inpaint", d, "x", "--mask", d, "--palette", "nes_crimson_hero", "--out", self.dir / "o.png"]):
            with self.subTest(cmd=argv[0]):
                code, out, _ = run(*argv, "--json", cwd=self.dir, env={"COMFY_URL": "localhost:1"})
                err = json.loads(out)["error"]
                self.assertEqual((code, err["param"]), (2, "comfy_url"), err)
                self.assertIn("COMFY_URL", err["msg"])
                self.assertEqual(err["suggestions"], ["http://localhost:1"])
        # MCP: the same resolver
        report, _, is_error = mcp_server.call_tool_sync("mode8_doctor", {})
        self.assertIn(report.get("comfy_url_source"), project.COMFY_URL_SOURCES)


# ------------------------------------------------------------------------------------------ T9-8: --quiet

class TestQuiet(_Tmp):
    def setUp(self) -> None:
        super().setUp()
        Image.new("RGBA", (8, 8), (200, 30, 30, 255)).save(self.dir / "red.png")

    def test_table(self) -> None:
        """(argv, exit, stdout printed?) in both formats: success prints nothing, a failed check its report,
        an error its message."""
        rows = [
            (["tile", "grass", "--out", "t.png"], 0, False),
            (["draft", "slime", "--out", "s.png"], 0, False),
            (["list", "formats"], 0, False),
            (["schema"], 0, False),
            (["lint", "red.png", "--size", "axb"], 2, True),             # usage: an invalid value
            (["lint", "red.png", "--palette", "gameboy_dmg"], 1, True),  # a failed check
            (["tile", "gras", "--out", "t.png"], 2, True),
            (["autotile", "gras", "--out-dir", "at"], 2, True),
        ]
        for flag in ("-q", "--quiet"):
            for argv, want, printed in rows:
                for fmt in ("--json", "--human"):
                    with self.subTest(argv=argv, flag=flag, fmt=fmt):
                        code, out, err = run(flag, *argv, fmt, cwd=self.dir)  # -q before the command works too
                        self.assertEqual(code, want, out + err)
                        shown = (out + err).strip()
                        self.assertEqual(bool(shown), printed, shown)
                        if printed and fmt == "--json":
                            self.assertIn('"ok": ', out)
                        if want == 1 and fmt == "--human":
                            self.assertIn("fails", out)
                        code2, out2, _ = run(*argv, flag, fmt, cwd=self.dir)  # ... and after it
                        self.assertEqual((code2, bool((out2 + _).strip())), (want, printed))

    def test_quiet_has_no_progress_and_is_documented_once(self) -> None:
        cli._OUT.reset("human", quiet=True)
        try:
            self.assertIsNone(cli._progress("gen"))
        finally:
            cli._OUT.reset()
        doc = json.loads(run("schema", "--section", "cli", "--json")[1])["cli"]
        self.assertIn("--quiet", [a["name"] for a in doc["global_flags"]])
        for name, command in doc["commands"].items():
            flags = [a["name"] for a in command.get("arguments", [])]
            self.assertNotIn("--quiet", flags, name)  # a global flag, listed once
        self.assertIn("quiet", doc["output"])
        self.assertIn("-q, --quiet", run("--human")[1])
        self.assertIn("--quiet", run("tile", "--help")[1])


# ------------------------------------------------------------------------------------ T9-8: list formats

class TestListFormats(_Tmp):
    def test_json_shape_matches_the_modules(self) -> None:
        from mode8.autotile import AUTOTILE_FORMATS
        from mode8.export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS
        from mode8.font import FONT_EXPORT_FORMATS
        from mode8.ui import UI_FORMATS

        code, out, _ = run("list", "formats", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(out)
        cat = doc["formats"]
        want = {"export": (EXPORT_FORMATS, DEFAULT_EXPORT_FORMATS), "autotile": (AUTOTILE_FORMATS, AUTOTILE_FORMATS),
                "ui": (UI_FORMATS, UI_FORMATS), "font": (FONT_EXPORT_FORMATS, FONT_EXPORT_FORMATS)}
        self.assertEqual(list(cat), list(want))
        for command, (formats, default) in want.items():
            with self.subTest(command=command):
                self.assertEqual(list(cat[command]["formats"]), list(formats))
                self.assertEqual(cat[command]["default"], list(default))
                for fmt, row in cat[command]["formats"].items():
                    self.assertTrue(row["about"], fmt)
                    self.assertTrue(row["files"], fmt)
                    self.assertEqual(row["default"], fmt in default)
                    self.assertNotIn("`", row["files"])
        self.assertEqual(cat["export"]["formats"]["unity"]["stability"], "experimental")
        self.assertIsNotNone(cat["autotile"]["always"])
        self.assertEqual(len(doc["items"]), sum(len(c["formats"]) for c in cat.values()))
        self.assertIn("formats", run("list", "--json")[1])

    def test_human_fits_the_width(self) -> None:
        for width in ("80", "60"):
            with self.subTest(width=width):
                code, out, _ = run("list", "formats", "--human", env={"MODE8_WIDTH": width, "NO_COLOR": "1"})
                self.assertEqual(code, 0)
                self.assertIn("mode8 export --formats", out)
                self.assertIn("(experimental)", out)
                for line in out.splitlines():
                    if not line.lstrip().startswith("mode8 export frames"):  # the example command stays whole
                        self.assertLessEqual(len(line), int(width), line)

    def test_unknown_format_points_at_the_list(self) -> None:
        d = self.dir / "f"
        d.mkdir()
        Image.new("RGBA", (8, 8), (200, 30, 30, 255)).save(d / "a_0.png")
        code, out, _ = run("export", d, "--out-dir", self.dir / "e", "--formats", "atlass", "--json")
        err = json.loads(out)["error"]
        self.assertEqual(code, 2)
        self.assertIn("mode8 list formats", err["hint"])
        self.assertEqual(err["suggestions"], ["atlas"])


# ------------------------------------------------------------------------------------- T9-8: MCP tools

class TestMcpAutotileInpaint(_Tmp):
    def test_registered(self) -> None:
        specs = mcp_server._tool_specs()
        self.assertEqual(list(specs), list(mcp_server.TOOL_NAMES))
        for name in ("mode8_autotile", "mode8_inpaint"):
            self.assertIn(name, specs)
            self.assertIn(name, mcp_server._THREADED_TOOLS)
        self.assertEqual(mcp_server.INPUT_PATHS["mode8_inpaint"],
                         {"master": "file", "mask": "file", "pins": "file", "workflow": "file"})

    def test_specs_are_the_same_every_time(self) -> None:
        """Building the catalog never mutates the shared schema fragments (a second list_tools used to show
        mode8_tile `out` as "Output directory" and verify `assets_dir` as a frame prefix)."""
        first = json.dumps({k: v["schema"] for k, v in mcp_server._tool_specs().items()}, sort_keys=True)
        second = json.dumps({k: v["schema"] for k, v in mcp_server._tool_specs().items()}, sort_keys=True)
        self.assertEqual(first, second)
        props = mcp_server._tool_specs()
        self.assertEqual(props["mode8_tile"]["schema"]["properties"]["out"]["description"], "Output PNG path.")
        self.assertNotIn("description", mcp_server._STR)

    def test_mcp_params_are_the_cli_flags(self) -> None:
        """The v1 naming rule (tests/test_contract_v1.py): every CLI flag is the kebab-case of a parameter."""
        import argparse

        specs = mcp_server._tool_specs()
        ap = cli._build_parser()
        deferred = {("inpaint", "--sheet-cols")}  # as gen: the review-sheet width is a CLI-only nicety for now
        for cmd, tool in (("autotile", "mode8_autotile"), ("inpaint", "mode8_inpaint")):
            params = set(specs[tool]["schema"]["properties"])
            for action in cli._subparser(ap, cmd)._actions:
                if isinstance(action, argparse._HelpAction) or action.dest in ("format", "quiet"):
                    continue
                with self.subTest(cmd=cmd, dest=action.dest):
                    longs = [f for f in action.option_strings if f.startswith("--")]
                    if not longs:
                        self.assertIn(action.dest, params)
                        continue
                    if (cmd, longs[0]) in deferred:
                        self.assertNotIn(action.dest, params)
                        continue
                    self.assertIn(action.dest, params)

    def test_autotile_table(self) -> None:
        tile = self.dir / "base.png"
        Image.new("RGBA", (16, 16), (90, 140, 60, 255)).save(tile)
        rows = [  # (args, error type or None, extra check)
            ({"source": "grass", "out_dir": "a", "name": "g"}, None, {"tile_count": 16}),
            ({"source": "brick", "out_dir": "b", "layout": "blob47", "formats": ["godot"]}, None, {"tile_count": 47}),
            ({"source": str(tile), "out_dir": "c", "formats": "tiled", "physics": False}, None, {"source_type": "file"}),
            ({"source": "ground_top", "out_dir": "d"}, None, {"view": "side"}),
            # the two-terrain transitions (T3) are sources too, so they are suggested after the kind
            ({"source": "gras", "out_dir": "e"}, "InputError",
             {"param": "source", "suggestions": ["grass", "grass_dirt", "grass_water"]}),
            ({"source": "grass_watr", "out_dir": "e"}, "InputError", {"param": "source", "suggestions": ["grass_water"]}),
            ({"source": "tiles/none.png", "out_dir": "e"}, "NotFoundError", {}),
            ({"source": "grass", "out_dir": "e", "formats": "godt"}, "InputError", {"param": "formats"}),
            ({"source": "grass", "out_dir": "e", "layout": "blob99"}, "InputError", {"param": "layout"}),
            ({"source": "grass", "out_dir": "e", "border_px": -1}, "InputError", {"param": "border_px"}),
            ({"out_dir": "e"}, "InputError", {"param": "source"}),
        ]
        old = os.getcwd()
        os.chdir(self.dir)
        try:
            for args, etype, extra in rows:
                with self.subTest(args=args):
                    report, previews, is_error = mcp_server.call_tool_sync("mode8_autotile", args)
                    if etype:
                        self.assertTrue(is_error, report)
                        self.assertEqual(report["error"]["type"], etype, report)
                        for k, v in extra.items():
                            self.assertEqual(report["error"].get(k), v, report)
                        continue
                    self.assertFalse(is_error, report)
                    self.assertEqual(report["tool"], "mode8_autotile")
                    for k, v in extra.items():
                        self.assertEqual(report[k], v)
                    self.assertTrue(all(os.path.isfile(f) for f in report["files"]))
                    self.assertEqual(previews, [(report["sheet"]["image"], None)])
                    want = set(args.get("formats") or ["godot", "tiled"]) if not isinstance(args.get("formats"), str) \
                        else {args["formats"]}
                    self.assertEqual(set(report["formats"]), want)
            # the CLI and MCP produce the same sheet for the same arguments
            run("autotile", "grass", "--out-dir", "cli", "--name", "g", "--json", cwd=self.dir)
            self.assertEqual((self.dir / "cli" / "g_autotile.png").read_bytes(),
                             (self.dir / "a" / "g_autotile.png").read_bytes())
        finally:
            os.chdir(old)

    def test_inpaint_table(self) -> None:
        from mode8.drafts import make_draft

        master = self.dir / "m.png"
        make_draft("knight_right", str(master), palette_path=PALETTE)
        w, h = Image.open(master).size
        mask = Image.new("L", (w, h), 0)
        for x in range(w // 4, w // 2):
            for y in range(h // 3):
                mask.putpixel((x, y), 255)
        mask.save(self.dir / "mask.png")
        base = {"master": str(master), "mask": str(self.dir / "mask.png"), "prompt": "golden helmet",
                "palette": "nes_crimson_hero", "out": str(self.dir / "o.png"), "n": 2, "seed": 5}
        errors = [  # (overrides, error type, param)
            ({"master": str(self.dir / "none.png")}, "NotFoundError", None),
            ({"pins": str(self.dir / "none.png")}, "NotFoundError", None),
            ({"palette": "nes_crimson_heroo"}, "InputError", "palette"),
            ({"prompt": "  "}, "InputError", "prompt"),
            ({"n": 0}, "InputError", "n"),
            ({"preset": "style"}, "InputError", "preset"),
            ({"comfy_url": "localhost:8188"}, "InputError", "comfy_url"),
            ({"comfy_url": CLOSED}, "BackendError", None),
        ]
        for over, etype, param in errors:
            with self.subTest(over=over):
                report, _, is_error = mcp_server.call_tool_sync("mode8_inpaint", {**base, **over})
                self.assertTrue(is_error, report)
                self.assertEqual(report["error"]["type"], etype, report)
                if param:
                    self.assertEqual(report["error"].get("param"), param, report)
        missing = {k: v for k, v in base.items() if k != "palette"}
        report, _, is_error = mcp_server.call_tool_sync("mode8_inpaint", missing)
        self.assertEqual((is_error, report["error"].get("param")), (True, "palette"))
        mc = StepComfy(steps=2, step_s=0.02, load_s=0.02)
        try:
            report, previews, is_error = mcp_server.call_tool_sync(
                "mode8_inpaint", {**base, "comfy_url": mc.url, "sheet": str(self.dir / "sheet.png")})
        finally:
            mc.close()
        self.assertFalse(is_error, report)
        self.assertEqual(report["tool"], "mode8_inpaint")
        self.assertTrue(report["outside_mask_untouched"])
        self.assertEqual(len(report["candidates"]), 2)
        self.assertTrue((self.dir / "o.png").is_file())
        self.assertEqual(previews, [(str(self.dir / "sheet.png"), 1)])


# --------------------------------------------------------------------------------- T9-8: live progress

class _FakeProgress:
    def __init__(self) -> None:
        self.style = Style()
        self.updates: list[tuple[str, float | None]] = []
        self.logs: list[str] = []

    def update(self, detail: str, eta: float | None = None) -> None:
        self.updates.append((detail, eta))

    def log(self, line: str) -> None:
        self.logs.append(line)


class TestProgressLine(_Tmp):
    def test_events_in_words(self) -> None:
        p = _FakeProgress()
        cb = gen_progress_callback(p, 2)  # type: ignore[arg-type]
        with mock.patch("mode8.humanize.time.monotonic", side_effect=[float(t) for t in range(100, 200)]):
            cb({"event": "submitted", "index": 1, "of": 2, "attempt": 1})
            cb({"event": "progress", "index": 1, "stage": "loading"})
            for k in (1, 2, 3, 4):
                cb({"event": "progress", "index": 1, "stage": "sampling", "step": k, "steps": 4})
            cb({"event": "progress", "index": 1, "stage": "waiting_for_backend"})
            cb({"event": "retry", "index": 1, "reason": "ComfyUI stopped answering"})
            cb({"event": "rendered", "index": 1})
            cb({"event": "scored", "index": 1, "pass": True, "failed_rules": []})
            cb({"event": "submitted", "index": 2, "attempt": 1})
            cb({"event": "progress", "index": 2, "stage": "some_new_stage", "pass": 2, "passes": 2})
            cb({"event": "scored", "index": 2, "pass": False, "failed_rules": ["detail_loss", "palette"]})
            cb({"event": "failed", "index": 3, "failure": {"msg": "ComfyUI reported an error"}})
            cb({"event": "mystery"})
        texts = [u[0] for u in p.updates]
        self.assertIn("candidate 1/2  queued on ComfyUI", texts)
        self.assertIn("candidate 1/2  loading models", texts)
        self.assertIn("candidate 1/2  sampling step 3/4", texts)
        self.assertIn("candidate 1/2  ComfyUI stopped answering, waiting for it", texts)
        self.assertIn("candidate 2/2 pass 2/2  some new stage", texts)
        self.assertNotIn("progress", texts)  # a stage-only event never shows the bare event name
        self.assertIsNone(p.updates[2][1], "no ETA from the first step alone")
        self.assertIsNotNone(p.updates[3][1], "an ETA once two steps were seen")
        self.assertEqual(len(p.logs), 4)
        self.assertIn("candidate 1/2", p.logs[1])
        self.assertIn("passes checks", p.logs[1])
        self.assertIn("too much detail was squeezed out", p.logs[2])
        self.assertIn("ComfyUI reported an error", p.logs[3])

    def test_inpaint_reports_the_composited_verdict(self) -> None:
        p = _FakeProgress()
        cb = gen_progress_callback(p, 1, kind="inpaint")  # type: ignore[arg-type]
        cb({"event": "scored", "index": 1, "pass": True, "failed_rules": []})  # the inner gen verdict: ignored
        self.assertEqual(p.logs, [])
        cb({"event": "composited", "index": 1, "pass": False, "changed_pixels": 40,
            "lint_errors": [{"rule": "palette"}]})
        self.assertEqual(len(p.logs), 1)
        self.assertIn("40 px changed", p.logs[0])

    def test_status_line_never_wraps(self) -> None:
        for width in ("40", "60", "100"):
            with self.subTest(width=width), mock.patch.dict(os.environ, {"MODE8_WIDTH": width}):
                pr = Progress("gen", stream=io.StringIO(), style=Style(unicode=True),
                              detail="candidate 3/4  sampling step 12/20 with a long explanation " * 2)
                pr.update(pr.detail, eta=75)
                text = pr.text()
                self.assertLessEqual(len(text), int(width) - 1, text)
                self.assertTrue(text.startswith("⠋ gen"))
                if width == "100":
                    self.assertIn("0:00", text)
        pr = Progress("gen", stream=io.StringIO(), style=Style(unicode=False), detail="x")
        pr.update("candidate 1/1  sampling step 2/8", eta=65)
        self.assertIn("about 1:05 left", pr.text())
        pr.update("candidate 1/1  decoding", eta=0)
        self.assertNotIn("left", pr.text())

    def test_gen_on_a_terminal_updates_every_two_seconds(self) -> None:
        """A real pseudo-terminal: the status line is redrawn at least every 2 s, shows the sampler step, leaves
        one line per candidate and is gone when the summary prints."""
        from mode8.drafts import make_draft

        # the default (neutral) palette: its knight passes every gate rule when echoed back, so the run exits 0
        # (on nes_crimson_hero the blockout's armour is a 2-tone ramp that value_structure fails)
        make_draft("knight_right", str(self.dir / "d.png"))
        mc = StepComfy(steps=6, step_s=0.5, load_s=1.5)
        try:
            env = sandbox_env(str(self.dir), NO_COLOR="1", COMFY_URL=mc.url)
            code, chunks = run_pty(["gen", "armored knight", "--draft", "d.png", "--out", "k.png", "--n", "2",
                                    "--seed", "7"], cwd=self.dir, env=env, cols=72)
        finally:
            mc.close()
        text = "".join(c for _, c in chunks)
        self.assertEqual(code, 0, text)
        stamps = [t for t, c in chunks]
        start = next(t for t, c in chunks if "\r" in c)
        end = next(t for t, c in chunks if "Generated" in c)
        gaps = [b - a for a, b in zip(stamps, stamps[1:]) if start <= a < end]
        self.assertTrue(gaps and max(gaps) <= 2.0, gaps)
        self.assertGreaterEqual(end - start, 4.0, "the mock render should take a few seconds")
        self.assertIn("sampling step", text)
        self.assertIn("loading models", text)
        self.assertIn("candidate 2/2", text)
        self.assertIn("left", text)  # an ETA appeared
        rows = [r for r in screen(text) if r]
        self.assertTrue(all(len(r) <= 72 for r in rows), rows)  # nothing wider than the terminal
        self.assertTrue(rows[0].startswith("  ✓ candidate 1/2"), rows)
        self.assertTrue(rows[1].startswith("  ✓ candidate 2/2"), rows)
        self.assertTrue(rows[2].startswith("✓ Generated k.png"), rows)
        self.assertFalse(any("⠋" in r or "sampling" in r for r in rows), "the status line is erased")

    def test_no_progress_line_when_piped_or_quiet(self) -> None:
        from mode8.drafts import make_draft

        make_draft("knight_right", str(self.dir / "d.png"))  # passes every gate rule when echoed (see above)
        mc = StepComfy(steps=2, step_s=0.05, load_s=0.05)
        try:
            env = sandbox_env(str(self.dir), NO_COLOR="1", COMFY_URL=mc.url)
            code, chunks = run_pty(["gen", "knight", "--draft", "d.png", "--out", "k.png", "--n", "1", "-q"],
                                   cwd=self.dir, env=env)
            self.assertEqual((code, "".join(c for _, c in chunks)), (0, ""))
            proc = subprocess.run([PY, "-m", "mode8.cli", "gen", "knight", "--draft", "d.png", "--out", "k2.png",
                                   "--n", "1", "--human"], cwd=self.dir, env=env, capture_output=True, text=True,
                                  timeout=120)
        finally:
            mc.close()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("\r", proc.stderr)
        self.assertIn("Generated", proc.stdout)


# ------------------------------------------------------------------------- T9-9: byte-stable transcripts

TRANSCRIPT = [
    "mode8", "mode8 tile --help", "mode8 list", "mode8 list formats", "mode8 list palettes",
    "mode8 init demo", "mode8 draft knight_right --out drafts/hero.png", "mode8 draft knigth_right --out k.png",
    "mode8 tile grass --variants 2 --out tiles/grass.png", "mode8 autotile brick --out-dir tiles/brick",
    "mode8 anim drafts/hero.png --rig humanoid --out-dir frames/hero",
    "mode8 export frames/hero --out-dir exports/hero --name hero",
    "mode8 lint drafts/hero.png --quality", "mode8 doctor",
    "mode8 import drafts/hero.png --project-root demo --name hero",
    "cd demo", "mode8 layers add --asset hero --image-path ../drafts/hero.png --name ink",
    "mode8 layers list --asset hero",
]


def _transcript(seed: str, width: str) -> str:
    base = tempfile.mkdtemp(prefix="m8tr_")
    try:
        home = os.path.join(base, "home")
        cwd = os.path.join(home, "work")
        os.makedirs(cwd)
        env = sandbox_env(home, NO_COLOR="1", MODE8_WIDTH=width, MODE8_FORMAT="human", PYTHONHASHSEED=seed)
        out = []
        for line in TRANSCRIPT:
            if line.startswith("cd "):
                cwd = os.path.join(cwd, line[3:])
                out.append(f"$ {line}")
                continue
            argv = [PY, "-m", "mode8.cli", *shlex.split(line)[1:]]
            p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
            out.append(f"$ {line}\n{p.stdout}{p.stderr}[exit {p.returncode}]")
        return "\n".join(out).replace(base, "<sandbox>")
    finally:
        import shutil

        shutil.rmtree(base, ignore_errors=True)


class TestStableTranscripts(TimeLimitMixin, unittest.TestCase):
    time_limit = 600

    def test_same_bytes_in_another_sandbox_and_hash_seed(self) -> None:
        a = _transcript("1", "80")
        b = _transcript("2", "80")
        self.assertEqual(a, b)
        self.assertNotIn("<sandbox>", a, "no absolute sandbox path reaches the output")
        self.assertNotIn("\x1b[", a)
        self.assertNotIn("journal entry 2", a, "no timestamped journal id in the layers summary")
        for chunk in a.split("\n$ "):
            if chunk.startswith("mode8 tile --help"):
                self.assertTrue(all(len(ln) <= 80 for ln in chunk.splitlines()[1:]))

    def test_width_sets_the_help_and_summary_layout(self) -> None:
        for width in (60, 100):
            with self.subTest(width=width):
                code, out, _ = run("tile", "--help", env={"MODE8_WIDTH": str(width), "COLUMNS": "200"})
                self.assertEqual(code, 0)
                lines = [ln for ln in out.splitlines() if not ln.startswith("  mode8 ")]  # examples stay whole
                self.assertLessEqual(max(len(ln) for ln in lines), width)
                if width == 100:
                    self.assertGreater(max(len(ln) for ln in lines), 80)
        self.assertEqual(output_width(io.StringIO(), {"MODE8_WIDTH": "72", "COLUMNS": "120"}), 72)
        self.assertEqual(output_width(io.StringIO(), {"COLUMNS": "120"}), 120)
        self.assertEqual(output_width(io.StringIO(), {}), 80)
        self.assertEqual(output_width(io.StringIO(), {"MODE8_WIDTH": "5"}), 40)
        long_warning = "the palette has no ramp for this material, so " * 6
        text = render_report("tile", {"ok": True, "out": "t.png", "size": [16, 16], "warnings": [long_warning]},
                             Ctx(Style(), width=60))
        self.assertTrue(all(len(ln) <= 60 for ln in text.splitlines()), text)


if __name__ == "__main__":
    unittest.main()
