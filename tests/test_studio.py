"""Offline tests for the `mode8 studio` backend (mode8.studio.app / mode8.studio.jobs).

Everything runs in-process: Starlette's TestClient drives the ASGI app and a real local
`http.server` stands in for ComfyUI (upload, queue, history polling, image download, interrupt),
so background `gen` / `inpaint` jobs exercise the full HTTP round-trip without a GPU.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from timeouts import TimeLimitMixin  # noqa: E402

try:
    import anyio
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from mode8.studio import create_app
    from mode8.studio.app import Studio
    HAVE_STUDIO = True
except ImportError:  # pragma: no cover - optional extra not installed
    HAVE_STUDIO = False

from mode8 import __version__, gen
from mode8.anim import _strip_outline
from mode8.aseprite import read_aseprite
from mode8.drafts import make_draft_image
from mode8.lint import add_outer_outline
from mode8.pixelize import load_palette, resolve_palette
from mode8.project import Mode8Project, init_project, sha256_file

TOKEN = "test-token-0123456789"
TEST_HOSTS = ["testserver"]  # Starlette's TestClient Host; not a production default
H = {"X-Mode8-Token": TOKEN}
CRIMSON = resolve_palette("nes_crimson_hero")


# ---------------------------------------------------------------------------
# Mock ComfyUI
# ---------------------------------------------------------------------------

class MockComfy:
    """Minimal ComfyUI API: /system_stats /object_info /upload/image /prompt /history /view /interrupt."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.prompts: dict[str, dict] = {}
        self.uploads: dict[str, bytes] = {}
        self.recolor: dict[tuple[int, int, int], tuple[int, int, int]] = {}
        self.interrupts = 0
        self.deleted: list[str] = []  # prompt ids removed via POST /queue {"delete": [...]}
        self.history_errors = 0  # next N /history requests answer HTTP 500 (connection-level failure)
        self.fail_prompts: set[str] = set()  # these prompt ids report a ComfyUI execution error
        self.running_override: list[str] | None = None  # force GET /queue queue_running
        self.hold = threading.Event()  # while set, /history reports nothing finished
        mc = self

        class Handler(BaseHTTPRequestHandler):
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
                if url.path == "/system_stats":
                    return self._json({"system": {"comfyui_version": "0.0-mock"}, "devices": [{"name": "mock"}]})
                if url.path == "/object_info":
                    return self._json({})
                if url.path == "/queue":
                    with mc.lock:
                        # While held, the first prompt is executing (deleting from the
                        # queue does not stop it, like ComfyUI); the rest are pending.
                        if mc.running_override is not None:
                            running = list(mc.running_override)
                        else:
                            running = list(mc.prompts)[:1] if mc.hold.is_set() else []
                        pending = ([p for p in mc.prompts if p not in running and p not in mc.deleted]
                                   if mc.hold.is_set() else [])
                    return self._json({"queue_running": [[i, p, {}, {}, []] for i, p in enumerate(running)],
                                       "queue_pending": [[i, p, {}, {}, []] for i, p in enumerate(pending)]})
                if url.path.startswith("/history/"):
                    pid = url.path.rsplit("/", 1)[-1]
                    with mc.lock:
                        if mc.history_errors > 0:
                            mc.history_errors -= 1
                            return self._send(b"{}", code=500)
                    if pid not in mc.prompts or pid in mc.deleted or mc.hold.is_set():
                        return self._json({})
                    if pid in mc.fail_prompts:
                        return self._json({pid: {"status": {"status_str": "error", "messages": ["boom"]},
                                                 "outputs": {}}})
                    return self._json({pid: {
                        "status": {"status_str": "success"},
                        "outputs": {"save": {"images": [{"filename": f"{pid}.png", "subfolder": "", "type": "output"}]}},
                    }})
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
                    return self._json({"prompt_id": pid, "number": len(mc.prompts)})
                if self.path == "/queue":
                    data = json.loads(body or b"{}")
                    with mc.lock:
                        mc.deleted.extend(data.get("delete") or [])
                    return self._json({})
                if self.path == "/interrupt":
                    with mc.lock:
                        mc.interrupts += 1
                    return self._json({})
                return self._send(b"{}", code=404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def render(self, graph: dict) -> bytes:
        """Echo the uploaded draft canvas (first LoadImage), applying the recolor table; text-to-image
        graphs (no LoadImage) get a smooth gradient at the latent's width x height."""
        draft = next((n["inputs"]["image"] for n in graph.values() if n["class_type"] == "LoadImage"), None)
        if draft is None:
            latent = next(n for n in graph.values() if n["class_type"].startswith("Empty"))
            w, h = latent["inputs"]["width"], latent["inputs"]["height"]
            y, x = np.mgrid[0:h, 0:w]
            grad = np.dstack([x * 255 // max(1, w - 1), y * 255 // max(1, h - 1), np.full_like(x, 96)])
            buf = io.BytesIO()
            Image.fromarray(grad.astype(np.uint8), "RGB").save(buf, "PNG")
            return buf.getvalue()
        arr = np.array(Image.open(io.BytesIO(self.uploads[draft])).convert("RGB"))
        out = arr.copy()
        for src, dst in self.recolor.items():
            out[(arr == src).all(axis=-1)] = dst
        buf = io.BytesIO()
        Image.fromarray(out).save(buf, "PNG")
        return buf.getvalue()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _keyed_bust_render(graph: dict) -> bytes:
    """A MockComfy.render for text-to-image portrait graphs: test_gen_doctor's keyed bust (a hooded head and
    shoulders in nes_crimson_hero colors on the style preset's ~7 px art grid, shaded in three values, on a flat
    key backdrop) at the latent's size. Portraits render keyed and are filled (T1-5, bg="fill"), so a
    palette-locked portrait job made from it can pass the gate."""
    from test_gen_doctor import _bust_png

    latent = next(n for n in graph.values() if n["class_type"].startswith("Empty"))
    return _bust_png(latent["inputs"]["width"], latent["inputs"]["height"])


def _rgba_b64(im: Image.Image) -> str:
    return base64.b64encode(im.convert("RGBA").tobytes()).decode()


def _decode_pixels(payload: dict) -> np.ndarray:
    raw = base64.b64decode(payload["rgba_b64"])
    return np.frombuffer(raw, dtype=np.uint8).reshape(payload["height"], payload["width"], 4).copy()


def _png(content: bytes) -> np.ndarray:
    return np.array(Image.open(io.BytesIO(content)).convert("RGBA"))


def _ws_recv(ws, timeout: float = 15.0) -> dict:
    """Receive one JSON WebSocket message, failing (not hanging) after `timeout` seconds."""

    async def _r():
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    msg = ws.portal.call(_r)
    if msg["type"] == "websocket.close":
        raise WebSocketDisconnect(code=msg.get("code", 1000))
    return json.loads(msg["text"])


def _ws_until(ws, pred, timeout: float = 20.0) -> tuple[dict, list[dict]]:
    deadline = time.monotonic() + timeout
    seen = []
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise AssertionError(f"no matching WebSocket event within {timeout}s; saw {[m.get('type') for m in seen]}")
        msg = _ws_recv(ws, timeout=left)
        seen.append(msg)
        if pred(msg):
            return msg, seen


def _opaque_interior_pixel(arr: np.ndarray) -> tuple[int, int]:
    """A non-black opaque pixel whose 4 neighbours are opaque and non-black."""
    h, w = arr.shape[:2]
    ok = (arr[..., 3] >= 128) & ~(arr[..., :3] == 0).all(axis=-1)
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            if ok[y, x] and ok[y - 1, x] and ok[y + 1, x] and ok[y, x - 1] and ok[y, x + 1]:
                return x, y
    raise AssertionError("no interior pixel")


@unittest.skipUnless(HAVE_STUDIO, 'needs pip install "mode8[studio]"')
class _StudioCase(TimeLimitMixin, unittest.TestCase):
    enable_watcher = False
    with_comfy = True
    time_limit = 120  # jobs talk to the mock ComfyUI: a wedged worker must fail the test, not hang the suite

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="studio-test")
        self.project = Mode8Project(self.root)
        self.comfy = MockComfy() if self.with_comfy else None
        env = {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}
        if self.comfy is not None:
            env["COMFY_URL"] = self.comfy.url
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()
        self.app = create_app(self.root, allowed_hosts=TEST_HOSTS, token=TOKEN, enable_watcher=self.enable_watcher,
                              comfy_url=self.comfy.url if self.comfy else None, poll_interval=0.02)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        studio: Studio = self.app.state.studio
        if self.comfy is not None:
            self.comfy.hold.clear()
        for j in studio.jobs.list_jobs():
            if j["status"] in ("queued", "running"):
                studio.jobs.cancel_job(j["job_id"])
        studio.jobs.shutdown(wait=True)
        self.client.close()
        self._env.stop()
        if self.comfy is not None:
            self.comfy.close()
        self._tmp.cleanup()

    # -- request helpers -----------------------------------------------------------
    def get(self, path: str, **kw):
        return self.client.get(path, headers=H, **kw)

    def post(self, path: str, body: dict | None = None, **kw):
        return self.client.post(path, headers=H, json=body if body is not None else {}, **kw)

    def put(self, path: str, body: dict, **kw):
        return self.client.put(path, headers=H, json=body, **kw)

    def create(self, name: str = "hero", archetype: str | None = "knight_right", **extra) -> dict:
        body = {"name": name, **extra}
        if archetype:
            body["archetype"] = archetype
        r = self.post("/api/assets", body)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def master(self, name: str = "hero") -> np.ndarray:
        r = self.get(f"/api/assets/{name}/pixels/master")
        self.assertEqual(r.status_code, 200, r.text)
        return _decode_pixels(r.json())

    def put_master(self, arr: np.ndarray, name: str = "hero", **extra):
        h, w = arr.shape[:2]
        return self.put(f"/api/assets/{name}/pixels/master",
                        {"width": w, "height": h, "rgba_b64": _rgba_b64(Image.fromarray(arr)), **extra})

    def wait_job(self, job_id: str, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            r = self.get(f"/api/jobs/{job_id}")
            self.assertEqual(r.status_code, 200, r.text)
            job = r.json()
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            if time.monotonic() > deadline:
                self.fail(f"job {job_id} still {job['status']}: {job['message']}")
            time.sleep(0.05)


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

class TestSecurity(_StudioCase):
    with_comfy = False

    def test_token_required_on_api(self) -> None:
        for path in ("/api/info", "/api/assets", "/api/palettes", "/api/jobs"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 401, path)
            self.assertFalse(r.json()["ok"])
            self.assertEqual(self.client.get(path, headers={"X-Mode8-Token": "wrong"}).status_code, 401)
        self.assertEqual(self.client.post("/api/assets", json={"name": "x"}).status_code, 401)
        self.assertFalse((self.root / "assets" / "x").exists())
        self.assertEqual(self.client.get("/api/info", headers=H).status_code, 200)
        self.assertEqual(self.client.get(f"/api/info?token={TOKEN}").status_code, 200)
        # unknown API routes are still token-gated (no route probing without the token)
        self.assertEqual(self.client.get("/api/nope").status_code, 401)
        self.assertEqual(self.client.get("/api/nope", headers=H).status_code, 404)

    def test_index_sets_session_cookie(self) -> None:
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r.headers["content-type"])
        self.assertNotIn("set-cookie", r.headers)
        self.assertEqual(self.client.get("/api/info").status_code, 401)
        r = self.client.get(f"/?token={TOKEN}")
        self.assertIn("mode8_token=", r.headers["set-cookie"])
        self.assertIn("httponly", r.headers["set-cookie"].lower())
        self.assertIn("samesite=strict", r.headers["set-cookie"].lower())
        self.assertEqual(self.client.get("/api/info").status_code, 200)  # cookie only

    def test_host_header_dns_rebinding_rejected(self) -> None:
        for host in ("evil.example", "evil.example:8420", "127.0.0.1.nip.io", "192.0.2.10:8420", "0.0.0.0"):
            r = self.client.get("/api/info", headers={**H, "Host": host})
            self.assertEqual(r.status_code, 403, host)
            self.assertEqual(self.client.get("/", headers={"Host": host}).status_code, 403)
        for host in ("127.0.0.1:8420", "localhost:8420", "localhost", "[::1]:8420", "LOCALHOST"):
            self.assertEqual(self.client.get("/api/info", headers={**H, "Host": host}).status_code, 200, host)
        r = self.client.get("/api/info", headers={**H, "Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)
        r = self.client.get("/api/info", headers={**H, "Origin": "http://localhost:8420"})
        self.assertEqual(r.status_code, 200)

    def test_websocket_requires_token(self) -> None:
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws"):
                pass
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws?token=wrong"):
                pass
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(f"/ws?token={TOKEN}", headers={"Host": "evil.example"}):
                pass
        with self.client.websocket_connect(f"/ws?token={TOKEN}") as ws:
            hello = ws.receive_json()
            self.assertEqual(hello["type"], "hello")
            self.assertEqual(hello["mode8_version"], __version__)
            ws.send_json({"type": "ping", "t": 7})
            self.assertEqual(ws.receive_json(), {"type": "pong", "t": 7})
        with self.client.websocket_connect("/ws", headers=H) as ws:
            self.assertEqual(ws.receive_json()["type"], "hello")

    def test_generated_token_and_no_token_mode(self) -> None:
        app = create_app(self.root, allowed_hosts=TEST_HOSTS, enable_watcher=False)
        tok = app.state.token
        self.assertIsInstance(tok, str)
        self.assertGreaterEqual(len(tok), 24)
        self.assertNotEqual(tok, create_app(self.root, allowed_hosts=TEST_HOSTS, enable_watcher=False).state.token)
        c = TestClient(app)
        self.assertEqual(c.get("/api/info").status_code, 401)
        self.assertEqual(c.get("/api/info", headers={"X-Mode8-Token": tok}).status_code, 200)
        open_app = create_app(self.root, allowed_hosts=TEST_HOSTS, require_token=False, enable_watcher=False)
        self.assertIsNone(open_app.state.token)
        oc = TestClient(open_app)
        self.assertEqual(oc.get("/api/info").status_code, 200)
        self.assertFalse(oc.get("/api/info").json()["token_required"])
        # host validation stays on even without a token
        self.assertEqual(oc.get("/api/info", headers={"Host": "evil.example"}).status_code, 403)

    def test_path_confinement(self) -> None:
        self.create()
        (Path(self._tmp.name) / "secret.png").write_bytes(b"secret")
        for bad in ("..", "...", ".hidden", "a b", "%2e%2e"):
            r = self.get(f"/api/assets/{bad}")
            self.assertIn(r.status_code, (400, 404), bad)
        self.assertEqual(self.get("/api/assets/hero/image/frame:..").status_code, 400)
        self.assertEqual(self.get("/api/assets/hero/image/frame:.secret").status_code, 400)
        self.assertEqual(self.get("/api/assets/hero/pixels/bogus").status_code, 400)
        self.assertEqual(self.get("/api/assets/hero/image/override:x%2F..%2F..%2Fsecret").status_code, 404)
        self.assertEqual(self.get("/api/exports/hero/mode8.toml").status_code, 400)
        self.assertEqual(self.get("/api/exports/hero/.._x.png").status_code, 400)
        self.assertEqual(self.get("/api/exports/..%2F..%2Fsecret.png/x.png").status_code, 404)
        self.assertEqual(self.get("/api/exports/hero/missing.png").status_code, 404)
        r = self.post("/api/assets", {"name": "../escape"})
        self.assertEqual(r.status_code, 400)
        self.assertFalse((self.root / "escape").exists())
        r = self.post("/api/assets/hero/palette-swap", {"palette": "../../secret"})
        self.assertEqual(r.status_code, 400)

    def test_source_route(self) -> None:
        r = self.client.get("/source")  # public: no token needed for the AGPL source offer
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True, "license": "AGPL-3.0-only", "mode8_version": __version__,
                                    "source_url": "https://github.com/danexpo/mode8"})
        r = self.client.get("/source", headers={"Accept": "text/html"}, follow_redirects=False)
        self.assertIn(r.status_code, (302, 307))
        self.assertEqual(r.headers["location"], "https://github.com/danexpo/mode8")

    def test_static_mount_and_placeholder(self) -> None:
        r = self.client.get("/")
        self.assertIn("Mode 8", r.text)
        self.assertEqual(self.client.get("/static/does-not-exist.js").status_code, 404)

    def test_bad_json_body(self) -> None:
        r = self.client.post("/api/assets", headers={**H, "Content-Type": "application/json"}, content=b"{nope")
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/assets", headers=H, json=[1, 2])
        self.assertEqual(r.status_code, 400)


# ---------------------------------------------------------------------------
# Info / palettes / doctor
# ---------------------------------------------------------------------------

class TestInfo(_StudioCase):
    def test_info(self) -> None:
        info = self.get("/api/info").json()
        self.assertEqual(info["mode8_version"], __version__)
        self.assertEqual(info["config"]["name"], "studio-test")
        self.assertEqual(info["project_root"], str(self.root.resolve()))
        self.assertEqual(info["comfy_url"], self.comfy.url)
        self.assertEqual(info["source_url"], "https://github.com/danexpo/mode8")
        self.assertIn("knight_right", info["archetypes"])
        self.assertIn("humanoid", info["rigs"])
        self.assertTrue(info["tile_kinds"])
        self.assertTrue(info["token_required"])
        self.assertEqual(info["art_types"], gen.art_type_catalog())
        self.assertEqual([a["id"] for a in info["art_types"]], list(gen.ART_TYPE_ORDER))
        scene = next(a for a in info["art_types"] if a["id"] == "scene")
        self.assertEqual((scene["default_size"], scene["preset"]), ([240, 135], "style"))  # BC3

    def test_palettes_bundled_and_project(self) -> None:
        (self.root / "palettes" / "my_pal.gpl").write_text(
            "GIMP Palette\nName: my_pal\n#\n255 0 0 red\n0 255 0 green\n", encoding="utf-8")
        pals = {p["name"]: p for p in self.get("/api/palettes").json()["palettes"]}
        self.assertIn("nes_crimson_hero", pals)
        crimson = pals["nes_crimson_hero"]
        self.assertEqual(crimson["source"], "bundled")
        self.assertEqual(crimson["colors"], [[int(v) for v in c] for c in load_palette(CRIMSON)])
        self.assertEqual(len(crimson["hex"]), len(crimson["colors"]))
        self.assertRegex(crimson["hex"][0], r"^#[0-9a-f]{6}$")
        mine = pals["my_pal"]
        self.assertEqual(mine["source"], "project")
        self.assertEqual(mine["path"], "palettes/my_pal.gpl")
        self.assertEqual(mine["colors"], [[255, 0, 0], [0, 255, 0]])
        self.assertEqual(mine["hex"], ["#ff0000", "#00ff00"])
        # a project palette can be used for new assets
        a = self.create("redgreen", archetype=None, palette="my_pal", size=[8, 8])
        self.assertEqual(a["palette"], "my_pal")
        self.assertEqual(a["palette_colors"], [[255, 0, 0], [0, 255, 0]])

    def test_doctor(self) -> None:
        r = self.get("/api/doctor?preset=kleinedit")
        self.assertEqual(r.status_code, 200, r.text)
        rep = r.json()
        self.assertTrue(rep["reachable"])
        self.assertEqual(rep["comfy_url"], self.comfy.url)
        self.assertEqual(list(rep["presets"]), ["kleinedit"])
        self.assertIn("missing_nodes", rep)
        self.assertEqual(self.get("/api/doctor").json()["presets"].keys(), {"kleinedit", "style"})  # BC8
        self.assertEqual(self.get("/api/doctor?preset=zctrl").status_code, 400)
        self.assertEqual(self.get("/api/doctor?preset=bogus").status_code, 400)

    def test_doctor_unreachable(self) -> None:
        self.comfy.close()
        app = create_app(self.root, allowed_hosts=TEST_HOSTS, token=TOKEN, enable_watcher=False, comfy_url=self.comfy.url)
        rep = TestClient(app).get("/api/doctor", headers=H).json()
        self.assertFalse(rep["reachable"])
        self.assertTrue(rep["hints"])
        self.comfy = MockComfy()  # tearDown closes a live server


# ---------------------------------------------------------------------------
# Asset lifecycle
# ---------------------------------------------------------------------------

class TestAssetLifecycle(_StudioCase):
    with_comfy = False

    def test_create_with_art_type_and_large_sizes(self) -> None:
        a = self.create("bust", archetype=None, art_type="portrait")
        self.assertEqual((a["size"], a["art_type"], a["sidecar"]["art_type"]), ([96, 96], "portrait", "portrait"))
        b = self.create("wide", archetype=None, art_type="scene", size=[480, 270])
        self.assertEqual((b["size"], b["art_type"]), ([480, 270], "scene"))
        c = self.create("big", archetype=None, size="512x512")
        self.assertEqual((c["size"], c["art_type"]), ([512, 512], None))
        self.assertNotIn("art_type", c["sidecar"])
        d = self.create("knight", art_type="sprite")
        self.assertEqual((d["archetype"], d["art_type"]), ("knight_right", "sprite"))
        # When archetype is given without explicit size, archetype's native size wins over art_type default_size.
        e = self.create("tower", archetype="isometric_tower", art_type="isometric")
        self.assertEqual((e["size"], e["art_type"]), ([96, 120], "isometric"))  # BC10 tower size
        r = self.post("/api/assets", {"name": "bad", "art_type": "nope"})
        self.assertEqual(r.status_code, 400, r.text)
        r = self.post("/api/assets", {"name": "huge", "size": [2048, 2048]})
        self.assertEqual(r.status_code, 400, r.text)

    def test_create_from_archetype(self) -> None:
        a = self.create()
        draft = make_draft_image("knight_right", CRIMSON)
        self.assertEqual(a["name"], "hero")
        self.assertEqual(a["size"], list(draft.size))
        self.assertEqual(a["palette"], "nes_crimson_hero")
        self.assertEqual(a["palette_colors"], [[int(v) for v in c] for c in load_palette(CRIMSON)])
        self.assertTrue(a["has_draft"])
        self.assertFalse(a["has_parts"] or a["has_pins"] or a["has_rig"])
        self.assertEqual(a["archetype"], "knight_right")
        self.assertEqual(a["facing"], "right")
        self.assertEqual(a["frames"], [])
        self.assertFalse(a["stale"])
        self.assertTrue(a["can_undo"])
        self.assertFalse(a["can_redo"])
        self.assertEqual(a["master_sha256"], sha256_file(self.root / "assets/hero/master.png"))
        self.assertTrue(a["lint"]["pass"], a["lint"])
        self.assertIn("draft_iou", a["lint"]["metrics"])
        self.assertIn("sidecar", a)
        np.testing.assert_array_equal(self.master(), np.array(add_outer_outline(draft)))
        np.testing.assert_array_equal(np.array(Image.open(self.root / "assets/hero/draft.png").convert("RGBA")),
                                      np.array(draft))
        listing = self.get("/api/assets").json()["assets"]
        self.assertEqual([x["name"] for x in listing], ["hero"])
        # same asset again -> 409; bad inputs -> 400
        self.assertEqual(self.post("/api/assets", {"name": "hero"}).status_code, 409)
        self.assertEqual(self.post("/api/assets", {"name": "x", "archetype": "dragon"}).status_code, 400)
        self.assertEqual(self.post("/api/assets", {"name": "x", "palette": "nope_palette"}).status_code, 400)
        self.assertEqual(self.post("/api/assets", {}).status_code, 400)
        self.assertEqual(self.get("/api/assets/ghost").status_code, 404)

    def test_create_blank(self) -> None:
        a = self.create("blank", archetype=None, size=[16, 12])
        self.assertEqual(a["size"], [16, 12])
        self.assertFalse(a["has_draft"])
        self.assertFalse(a["lint"]["pass"])  # empty sprite
        px = self.get("/api/assets/blank/pixels/master").json()
        self.assertEqual((px["width"], px["height"]), (16, 12))
        self.assertFalse(_decode_pixels(px).any())

    def test_images_and_pixels(self) -> None:
        self.create()
        r = self.get("/api/assets/hero/image/master")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "image/png")
        self.assertEqual(r.content, (self.root / "assets/hero/master.png").read_bytes())
        self.assertEqual(self.get("/api/assets/hero/image/draft").status_code, 200)
        self.assertEqual(self.get("/api/assets/hero/image/pins").status_code, 404)
        self.assertEqual(self.get("/api/assets/hero/image/parts_overlay").status_code, 404)
        self.assertEqual(self.get("/api/assets/hero/image/frame:idle").status_code, 404)
        px = self.get("/api/assets/hero/pixels/master").json()
        self.assertEqual(px["sha256"], sha256_file(self.root / "assets/hero/master.png"))
        np.testing.assert_array_equal(_decode_pixels(px), _png(r.content))
        # missing optional layers come back blank (editable) instead of 404
        pins = self.get("/api/assets/hero/pixels/pins").json()
        self.assertFalse(pins["exists"])
        self.assertIsNone(pins["sha256"])
        self.assertFalse(_decode_pixels(pins).any())
        self.assertEqual(self.get("/api/assets/hero/pixels/frame:idle").status_code, 404)

    def test_edit_pins_conflict_undo_redo(self) -> None:
        a = self.create()
        orig = self.master()
        x, y = _opaque_interior_pixel(orig)
        pal = load_palette(CRIMSON)
        new_col = next(c for c in pal if tuple(c) != tuple(orig[y, x, :3]))
        edit = orig.copy()
        edit[y, x, :3] = new_col
        edit[y, x + 1, :3] = new_col
        r = self.put_master(edit, expected_sha256=a["master_sha256"], update_pins=True)
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["pins_changed"], 2 - int((orig[y, x + 1, :3] == new_col).all()))
        self.assertEqual(res["sha256"], sha256_file(self.root / "assets/hero/master.png"))
        self.assertEqual(res["previous_sha256"], a["master_sha256"])
        self.assertTrue(res["lint"]["pass"])
        self.assertTrue(res["can_undo"])
        self.assertFalse(res["can_redo"])
        self.assertFalse(res["stale"])
        np.testing.assert_array_equal(self.master(), edit)
        pins = _decode_pixels(self.get("/api/assets/hero/pixels/pins").json())
        self.assertEqual(int((pins[..., 3] >= 128).sum()), res["pins_changed"])
        self.assertEqual(pins[y, x, 3], 255)
        self.assertTrue(self.get("/api/assets/hero").json()["has_pins"])

        # optimistic concurrency: a stale hash is refused and nothing is written
        stale = orig.copy()
        stale[0, 0] = (255, 255, 255, 255)
        r = self.put_master(stale, expected_sha256=a["master_sha256"])
        self.assertEqual(r.status_code, 409)
        body = r.json()
        self.assertEqual(body["ok"], False)
        self.assertTrue(body["error"]["conflict"])
        self.assertEqual(body["error"]["expected_sha256"], a["master_sha256"])
        self.assertEqual(body["error"]["actual_sha256"], res["sha256"])
        np.testing.assert_array_equal(self.master(), edit)

        # undo restores master + pins, redo re-applies them
        u = self.post("/api/assets/hero/undo")
        self.assertEqual(u.status_code, 200, u.text)
        u = u.json()
        self.assertEqual(u["sha256"], a["master_sha256"])
        self.assertTrue(u["can_redo"])
        self.assertTrue(u["lint"]["pass"])
        self.assertEqual(u["summary"]["name"], "hero")
        self.assertFalse(u["summary"]["has_pins"])
        np.testing.assert_array_equal(self.master(), orig)
        rd = self.post("/api/assets/hero/redo").json()
        self.assertEqual(rd["sha256"], res["sha256"])
        self.assertFalse(rd["can_redo"])
        np.testing.assert_array_equal(self.master(), edit)
        self.assertTrue(rd["summary"]["has_pins"])
        r = self.post("/api/assets/hero/redo")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["type"], "NothingToRedoError")
        self.assertFalse(r.json()["error"]["can_redo"])
        hist = self.get("/api/assets/hero/history").json()["entries"]
        self.assertEqual([e["op"] for e in hist], ["create_asset", "studio_edit", "undo", "redo"])
        self.assertEqual(hist[1]["actor"], "human")

        # bad payloads
        self.assertEqual(self.put("/api/assets/hero/pixels/master", {"width": 2, "height": 2, "rgba_b64": "AAAA"}).status_code, 400)
        self.assertEqual(self.put("/api/assets/hero/pixels/master", {"width": 2, "height": 2, "rgba_b64": "!!"}).status_code, 400)
        self.assertEqual(self.put("/api/assets/hero/pixels/master", {"rgba_b64": "AAAA"}).status_code, 400)
        self.assertEqual(self.put_master(edit, actor="robot").status_code, 400)
        r = self.put("/api/assets/hero/pixels/parts_overlay", {"width": 1, "height": 1, "rgba_b64": "AAAAAA=="})
        self.assertEqual(r.status_code, 400)

    def test_agent_edit_is_visible_and_undoable_from_studio(self) -> None:
        self.create()
        orig = self.master()
        edit = orig.copy()
        x, y = _opaque_interior_pixel(orig)
        edit[y, x, :3] = load_palette(CRIMSON)[0]
        Mode8Project(self.root).save_master("hero", Image.fromarray(edit), actor="agent")
        np.testing.assert_array_equal(self.master(), edit)
        u = self.post("/api/assets/hero/undo").json()
        self.assertEqual(u["actor"], "agent")
        np.testing.assert_array_equal(self.master(), orig)

    def test_lint_and_fix(self) -> None:
        self.create()
        arr = self.master()
        x, y = _opaque_interior_pixel(arr)
        arr[y, x, :3] = (1, 254, 3)  # off-palette
        arr[0, 0] = (200, 10, 10, 90)  # semi-transparent stray
        self.assertEqual(self.put_master(arr).status_code, 200)
        rep = self.post("/api/assets/hero/lint").json()
        self.assertFalse(rep["pass"])
        rules = {e["rule"]: e for e in rep["errors"]}
        self.assertIn("palette", rules)
        self.assertIn([x, y], rules["palette"]["pixels"])
        self.assertEqual(rules["palette"]["pixel_count"], 1)
        self.assertIn("alpha", rules)
        self.assertEqual(rep["lint"]["errors"], rep["errors"])
        ib = self.post("/api/assets/hero/lint", {"check_interior_black": True}).json()
        self.assertIn("interior_black_pixels", ib["metrics"])
        before = sha256_file(self.root / "assets/hero/master.png")
        fx = self.post("/api/assets/hero/lint", {"fix": True, "metric": "oklab"})
        self.assertEqual(fx.status_code, 200, fx.text)
        fx = fx.json()
        self.assertTrue(fx["pass"], fx["errors"])
        self.assertTrue(fx["changed"])
        self.assertEqual(fx["fixed"]["palette_snapped"], 1)
        self.assertGreaterEqual(fx["fixed"]["alpha_binarized"], 1)
        self.assertNotEqual(fx["sha256"], before)
        self.assertTrue(fx["can_undo"])
        self.assertEqual(self.post("/api/assets/hero/lint", {"fix": True, "metric": "bogus"}).status_code, 400)
        self.post("/api/assets/hero/undo")
        self.assertEqual(sha256_file(self.root / "assets/hero/master.png"), before)

    def test_outline_is_idempotent(self) -> None:
        self.create()
        outlined = self.master()
        bare = np.array(_strip_outline(Image.fromarray(outlined)))
        self.put_master(bare)
        self.assertFalse((self.master() == outlined).all())
        r = self.post("/api/assets/hero/outline").json()
        self.assertTrue(r["ok"])
        self.assertTrue(r["lint"]["pass"])
        np.testing.assert_array_equal(self.master(), outlined)
        r2 = self.post("/api/assets/hero/outline").json()
        self.assertEqual(r2["sha256"], r["sha256"])

    def test_palette_swap(self) -> None:
        self.create()
        orig = self.master()
        r = self.post("/api/assets/hero/palette-swap", {"palette": "nes_bone_knight", "metric": "oklab"})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        bone = load_palette(resolve_palette("nes_bone_knight"))
        self.assertEqual(res["palette"], "nes_bone_knight")
        self.assertEqual(res["palette_colors"], [[int(v) for v in c] for c in bone])
        self.assertTrue(res["lint"]["pass"], res["lint"])
        new = self.master()
        np.testing.assert_array_equal(new[..., 3], orig[..., 3])
        black = (orig[..., :3] == 0).all(axis=-1) & (orig[..., 3] >= 128)
        np.testing.assert_array_equal(new[black], orig[black])
        allowed = {tuple(int(v) for v in c) for c in bone} | {(0, 0, 0)}
        used = {tuple(int(v) for v in c) for c in new[new[..., 3] >= 128][:, :3]}
        self.assertTrue(used <= allowed, used - allowed)
        a = self.get("/api/assets/hero").json()
        self.assertEqual(a["palette"], "nes_bone_knight")
        self.assertEqual(a["sidecar"]["palette"], "nes_bone_knight")
        d = self.post("/api/assets/hero/palette-swap", {"palette": "nes_bone_knight", "dither": "bayer4"})
        self.assertEqual(d.status_code, 200)
        self.assertEqual(self.post("/api/assets/hero/palette-swap", {"palette": "nes_bone_knight", "dither": "x"}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/palette-swap", {}).status_code, 400)
        self.post("/api/assets/hero/undo")
        self.post("/api/assets/hero/undo")
        self.assertEqual(self.get("/api/assets/hero").json()["palette"], "nes_crimson_hero")
        np.testing.assert_array_equal(self.master(), orig)

    def test_draft_endpoint_and_draft_pixels(self) -> None:
        self.create("blob", archetype=None, size=[32, 36])
        r = self.post("/api/assets/blob/draft", {"archetype": "humanoid_right"})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["size"], [32, 36])
        self.assertEqual(res["sha256"], sha256_file(self.root / "assets/blob/draft.png"))
        self.assertTrue(res["lint"]["pass"], res["lint"])
        a = self.get("/api/assets/blob").json()
        self.assertTrue(a["has_draft"])
        self.assertEqual(a["sidecar"]["draft"], "draft.png")
        self.assertEqual(a["archetype"], "humanoid_right")
        px = self.get("/api/assets/blob/pixels/draft").json()
        arr = _decode_pixels(px)
        arr[0, 0] = (0, 0, 0, 255)
        r = self.put("/api/assets/blob/pixels/draft", {"width": 32, "height": 36, "rgba_b64": _rgba_b64(Image.fromarray(arr)),
                                                       "expected_sha256": px["sha256"]})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.put("/api/assets/blob/pixels/draft", {"width": 32, "height": 36, "rgba_b64": _rgba_b64(Image.fromarray(arr)),
                                                       "expected_sha256": px["sha256"]})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.post("/api/assets/blob/draft", {"archetype": "nope"}).status_code, 400)
        r = self.post("/api/assets/blob/draft", {"archetype": "slime", "size": [20, 16], "palette": "nes_ember_beast"})
        self.assertEqual(r.json()["size"], [20, 16])

    def test_pins_pixels_put(self) -> None:
        self.create()
        w, h = self.get("/api/assets/hero").json()["size"]
        pins = np.zeros((h, w, 4), dtype=np.uint8)
        pins[3, 4] = (255, 255, 255, 255)
        r = self.put("/api/assets/hero/pixels/pins", {"width": w, "height": h, "rgba_b64": _rgba_b64(Image.fromarray(pins))})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["sha256"], sha256_file(self.root / "assets/hero/pins.png"))
        np.testing.assert_array_equal(_decode_pixels(self.get("/api/assets/hero/pixels/pins").json()), pins)
        bad = {"width": 2, "height": 2, "rgba_b64": _rgba_b64(Image.new("RGBA", (2, 2)))}
        self.assertEqual(self.put("/api/assets/hero/pixels/pins", bad).status_code, 400)
        self.assertEqual(self.get("/api/assets/hero/image/pins").status_code, 200)

    def test_parts_default_propose_and_edit(self) -> None:
        a = self.create()
        w, h = a["size"]
        r = self.post("/api/assets/hero/parts", {"mode": "default", "rig": "humanoid", "facing": "right"})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        self.assertTrue(res["ok"])
        self.assertTrue(res["rig_written"])
        self.assertIn("torso", res["legend"]["name_to_id"])
        self.assertEqual(res["rig"]["part_ids"], res["legend"]["name_to_id"])
        self.assertTrue((self.root / "assets/hero/rig.json").is_file())
        det = self.get("/api/assets/hero").json()
        self.assertTrue(det["has_parts"] and det["has_rig"])
        self.assertEqual(det["parts_legend"]["rig"], "humanoid")
        self.assertEqual(det["rig"]["name"], "humanoid_parts")
        px = self.get("/api/assets/hero/pixels/parts").json()
        labels = np.frombuffer(base64.b64decode(px["parts_b64"]), dtype=np.uint8).reshape(h, w)
        opaque = self.master()[..., 3] >= 128
        self.assertTrue((labels[opaque] > 0).all())
        self.assertTrue((labels[~opaque] == 0).all())
        self.assertEqual(len(base64.b64decode(px["rgba_b64"])), w * h * 4)
        self.assertEqual(px["legend"]["rig"], "humanoid")
        ov = self.get("/api/assets/hero/image/parts_overlay")
        self.assertEqual(ov.status_code, 200)
        ov_arr = _png(ov.content)
        self.assertTrue((ov_arr[opaque][:, 3] > 0).all())
        raw = self.get("/api/assets/hero/image/parts")
        self.assertEqual(Image.open(io.BytesIO(raw.content)).mode, "L")

        # default again keeps the existing rig.json; propose always rewrites it
        again = self.post("/api/assets/hero/parts", {"mode": "default"}).json()
        self.assertFalse(again["rig_written"])
        prop = self.post("/api/assets/hero/parts", {"mode": "propose", "facing": "right"}).json()
        self.assertTrue(prop["rig_written"])
        self.assertEqual(prop["legend"]["facing"], "right")
        self.assertNotIn("rig_spec", prop["legend"])
        self.assertEqual(prop["rig"]["part_ids"], {k: v for k, v in prop["rig"]["part_ids"].items()})
        self.assertEqual(self.post("/api/assets/hero/parts", {"mode": "magic"}).status_code, 400)
        self.assertEqual(self.post("/api/assets/hero/parts", {"rig": "dragon"}).status_code, 400)

        # paint labels directly (raw L bytes) and read them back
        new_labels = labels.copy()
        new_labels[opaque] = 4
        r = self.put("/api/assets/hero/pixels/parts", {"width": w, "height": h,
                                                       "parts_b64": base64.b64encode(new_labels.tobytes()).decode()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["part_ids"], [4])
        back = self.get("/api/assets/hero/pixels/parts").json()
        np.testing.assert_array_equal(np.frombuffer(base64.b64decode(back["parts_b64"]), dtype=np.uint8).reshape(h, w), new_labels)
        self.assertEqual(back["sha256"], r.json()["sha256"])
        bad = {"width": 2, "height": 2, "parts_b64": base64.b64encode(bytes(4)).decode()}
        self.assertEqual(self.put("/api/assets/hero/pixels/parts", bad).status_code, 400)

    def test_rig_override_survives_rerig(self) -> None:
        self.create()
        self.post("/api/assets/hero/parts", {"mode": "default"})
        r = self.post("/api/assets/hero/rig", {})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        names = [f["name"] for f in res["frames"]]
        self.assertIn("idle", names)
        self.assertIn("walk_0", names)
        self.assertTrue(res["parts_rig"])
        self.assertIn("walk", res["animations"])
        self.assertFalse(res["stale"])
        self.assertEqual(res["override_report"]["total_override_pixels"], 0)
        idle_url = next(f["url"] for f in res["frames"] if f["name"] == "idle")
        self.assertEqual(idle_url, "/api/assets/hero/image/frame:idle")
        self.assertEqual(self.get(idle_url).status_code, 200)

        # hand-edit one pixel of the idle frame -> sparse override
        fpx = self.get("/api/assets/hero/pixels/frame:idle").json()
        frame = _decode_pixels(fpx)
        x, y = _opaque_interior_pixel(frame)
        col = next(c for c in load_palette(CRIMSON) if tuple(c) != tuple(frame[y, x, :3]))
        frame[y, x, :3] = col
        body = {"width": fpx["width"], "height": fpx["height"], "rgba_b64": _rgba_b64(Image.fromarray(frame)),
                "expected_sha256": fpx["sha256"]}
        r = self.put("/api/assets/hero/pixels/frame:idle", body)
        self.assertEqual(r.status_code, 200, r.text)
        put = r.json()
        self.assertEqual(put["override_stats"], {"pixels": 1, "paint_pixels": 1, "erase_pixels": 0})
        self.assertEqual(put["sha256"], sha256_file(self.root / "assets/hero/frames/idle.png"))
        self.assertEqual(self.put("/api/assets/hero/pixels/frame:idle", body).status_code, 409)  # stale hash
        det = self.get("/api/assets/hero").json()
        idle = next(f for f in det["frames"] if f["name"] == "idle")
        self.assertTrue(idle["has_override"])
        ov = _decode_pixels(self.get("/api/assets/hero/pixels/override:idle").json())
        self.assertEqual(int((ov[..., 3] > 0).sum()), 1)
        self.assertEqual(self.get("/api/assets/hero/image/override:idle").status_code, 200)

        # editing again stays a 1-pixel diff against the rig frame (not against the edited frame)
        frame2 = _decode_pixels(self.get("/api/assets/hero/pixels/frame:idle").json())
        x2, y2 = next((xx, yy) for yy in range(frame2.shape[0]) for xx in range(frame2.shape[1])
                      if frame2[yy, xx, 3] >= 128 and (xx, yy) != (x, y) and not (frame2[yy, xx, :3] == 0).all())
        frame2[y2, x2, :3] = col if tuple(frame2[y2, x2, :3]) != tuple(col) else load_palette(CRIMSON)[0]
        r = self.put("/api/assets/hero/pixels/frame:idle", {"width": fpx["width"], "height": fpx["height"],
                                                             "rgba_b64": _rgba_b64(Image.fromarray(frame2))})
        self.assertEqual(r.json()["override_stats"]["pixels"], 2)

        # change the master -> frames stale; re-rig keeps the override composed in
        m = self.master()
        mx, my = _opaque_interior_pixel(m)
        m[my, mx, :3] = load_palette(CRIMSON)[-1]
        self.put_master(m)
        self.assertTrue(self.get("/api/assets/hero").json()["stale"])
        rr = self.post("/api/assets/hero/rig", {}).json()
        self.assertFalse(rr["stale"])
        self.assertEqual(rr["override_report"]["total_override_pixels"], 2)
        self.assertIn("idle", rr["override_report"]["frames"])
        after = _decode_pixels(self.get("/api/assets/hero/pixels/frame:idle").json())
        np.testing.assert_array_equal(after[y, x], frame[y, x])
        np.testing.assert_array_equal(after[y2, x2], frame2[y2, x2])

        # reverting the frame to the rig output removes the override entirely
        rig_now = Studio.rig_frame(self.app.state.studio, "hero", "idle")
        r = self.put("/api/assets/hero/pixels/frame:idle", {"width": rig_now.width, "height": rig_now.height,
                                                             "rgba_b64": _rgba_b64(rig_now)})
        self.assertEqual(r.json()["override_stats"]["pixels"], 0)
        self.assertFalse((self.root / "assets/hero/overrides/idle.png").exists())

    def test_rig_without_parts_and_custom(self) -> None:
        self.create("wolf", archetype="quadruped_left")
        r = self.post("/api/assets/wolf/rig", {"use_parts": False})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        self.assertEqual(res["rig"], "quadruped")
        self.assertFalse(res["parts_rig"])
        self.assertEqual(res["facing"], "left")
        self.assertTrue(res["frames"])
        self.assertEqual(self.post("/api/assets/wolf/rig", {"rig": "dragon"}).status_code, 400)
        custom = {"name": "bob", "canonical_facing": "left", "units": "ratio",
                  "parts": {"body": {"box": [0, 0, 1, 1]}},
                  "frames": {"up": {"ops": [{"part": "body", "dy": -1}]}, "down": {"ops": [{"part": "body", "dy": 0}]}}}
        r = self.post("/api/assets/wolf/rig", {"rig": custom, "use_parts": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sorted(f["name"] for f in r.json()["frames"]), ["down", "up"])
        self.assertEqual(json.loads((self.root / "assets/wolf/rig.json").read_text())["name"], "bob")
        det = self.get("/api/assets/wolf").json()
        self.assertEqual(det["frame_names"], ["down", "up"])
        self.assertEqual(det["rig"]["name"], "bob")

    def test_export_all_formats(self) -> None:
        self.create()
        self.post("/api/assets/hero/parts", {"mode": "default"})
        rig = self.post("/api/assets/hero/rig", {}).json()
        nframes = len(rig["frames"])
        r = self.post("/api/assets/hero/export", {"formats": ["atlas", "godot", "gif", "aseprite"], "fps": 10, "gif_scale": 2})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["out_dir"], "exports/hero")
        self.assertEqual(res["frame_count"], nframes)
        self.assertEqual(set(res["paths"]), {"atlas_png", "atlas_json", "godot_tres", "gif", "aseprite"})
        for key, rel in res["paths"].items():
            self.assertTrue((self.root / rel).is_file(), rel)
            self.assertTrue(rel.startswith("exports/hero/"))
        gif = self.get(res["urls"]["gif"])
        self.assertEqual(gif.status_code, 200)
        self.assertEqual(gif.headers["content-type"], "image/gif")
        self.assertTrue(gif.content.startswith(b"GIF8"))
        self.assertEqual(gif.content, (self.root / res["paths"]["gif"]).read_bytes())
        atlas = self.get(res["urls"]["atlas_json"]).json()
        self.assertEqual(len(atlas["frames"]), nframes)
        self.assertIn("walk", atlas["animations"] if "animations" in atlas else atlas["meta"].get("animations", {}))
        tres = self.get(res["urls"]["godot_tres"])
        self.assertIn("SpriteFrames", tres.text)
        self.assertEqual(self.get(res["urls"]["atlas_png"]).headers["content-type"], "image/png")
        ase_resp = self.get(res["urls"]["aseprite"])
        self.assertEqual(ase_resp.status_code, 200)
        ase = read_aseprite(str(self.root / res["paths"]["aseprite"]))
        self.assertEqual(len(ase["frames"]), nframes)
        self.assertIn("walk", [t["name"] for t in ase["tags"]])
        self.assertEqual(self.post("/api/assets/hero/export", {"formats": ["psd"]}).status_code, 400)

    def test_export_master_only(self) -> None:
        self.create("rock", archetype="slime")
        res = self.post("/api/assets/rock/export", {"formats": ["gif", "aseprite"]}).json()
        self.assertEqual(res["frame_count"], 1)
        self.assertEqual(set(res["paths"]), {"gif", "aseprite"})
        self.assertEqual(self.get(res["urls"]["gif"]).status_code, 200)
        res = self.post("/api/assets/rock/export").json()  # default: every format
        self.assertEqual(set(res["paths"]), {"atlas_png", "atlas_json", "godot_tres", "gif", "aseprite"})


# ---------------------------------------------------------------------------
# Background jobs against the mock ComfyUI
# ---------------------------------------------------------------------------

class TestJobs(_StudioCase):
    def _setup_recolor(self, name: str = "hero") -> None:
        """The mock generator repaints the draft's most common color as another palette color (one the draft
        does not use when there is one; BC10 shaded blockouts use every color of a small palette)."""
        draft = np.array(Image.open(self.root / f"assets/{name}/draft.png").convert("RGBA"))
        opaque = draft[..., 3] >= 128
        cols, counts = np.unique(draft[opaque][:, :3], axis=0, return_counts=True)
        src = tuple(int(v) for v in cols[np.argmax(counts)])
        used = {tuple(int(v) for v in c) for c in cols}
        pal = [tuple(int(v) for v in c) for c in load_palette(CRIMSON)]
        dst = next((c for c in pal if c not in used), None) or max(
            (c for c in pal if c != src), key=lambda c: sum((a - b) ** 2 for a, b in zip(c, src)))
        self.comfy.recolor = {src: dst}
        self.recolor_baseline = {c: int((draft[opaque][:, :3] == c).all(axis=-1).sum()) for c in (src, dst)}

    def _pin_one(self) -> tuple[int, int, np.ndarray]:
        arr = self.master()
        x, y = _opaque_interior_pixel(arr)
        draft = np.array(Image.open(self.root / "assets/hero/draft.png").convert("RGBA"))
        # Never a color the generator could paint at (x, y): none of the draft's colors around it, nor a
        # recolor target, nor the master's own pixel there.
        near = {tuple(int(v) for v in c) for c in draft[max(0, y - 2):y + 3, max(0, x - 2):x + 3, :3].reshape(-1, 3)}
        near |= {self.comfy.recolor.get(c, c) for c in near} | set(self.comfy.recolor.values())
        near.add(tuple(int(v) for v in arr[y, x, :3]))
        col = next(tuple(int(v) for v in c) for c in load_palette(CRIMSON) if tuple(int(v) for v in c) not in near)
        arr[y, x, :3] = col
        r = self.put_master(arr, update_pins=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["pins_changed"], 1)
        return x, y, arr

    def test_gen_job_candidates_and_accept_preserves_pins(self) -> None:
        self.create()
        self._setup_recolor()
        x, y, pinned = self._pin_one()
        r = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "a crimson knight", "n": 2, "seed": 11})
        self.assertEqual(r.status_code, 202, r.text)
        job = r.json()
        self.assertEqual(job["kind"], "gen")
        self.assertEqual(job["asset"], "hero")
        self.assertIn(job["status"], ("queued", "running", "completed"))
        self.assertTrue(job["candidates_dir"].startswith(".mode8/candidates/"))
        done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual(done["progress"], 1.0)
        self.assertEqual([c["index"] for c in done["candidates"]], [1, 2])
        self.assertEqual([c["seed"] for c in done["candidates"]], [11, 12])
        self.assertIn(done["result"]["chosen_index"], (1, 2))
        # T1-1 (BC19): a draft-guided job renders two passes per candidate by default (repaint + clean-up)
        self.assertEqual(len(self.comfy.prompts), 4)
        self.assertEqual(done["result"]["passes"], 2)
        cdir = self.root / done["candidates_dir"]
        self.assertTrue((cdir / "cand_1.png").is_file())
        self.assertIn({k: v for k, v in done.items() if k != "ok"}, self.get("/api/jobs").json()["jobs"])

        cand = self.get(done["candidates"][0]["url"])
        self.assertEqual(cand.status_code, 200)
        self.assertEqual(cand.headers["content-type"], "image/png")
        cand_arr = _png(cand.content)
        self.assertEqual(cand_arr.shape, pinned.shape)
        self.assertNotEqual(tuple(cand_arr[y, x, :3]), tuple(pinned[y, x, :3]))  # generator overwrote the pin
        self.assertEqual(self.get(f"/api/jobs/{job['job_id']}/candidate/9").status_code, 404)
        self.assertEqual(self.get("/api/jobs/nope").status_code, 404)

        before = sha256_file(self.root / "assets/hero/master.png")
        r = self.post(f"/api/jobs/{job['job_id']}/accept", {"index": 1, "expected_sha256": "0" * 64})
        self.assertEqual(r.status_code, 409)
        r = self.post(f"/api/jobs/{job['job_id']}/accept", {"index": 1, "expected_sha256": before})
        self.assertEqual(r.status_code, 200, r.text)
        acc = r.json()
        self.assertTrue(acc["ok"])
        self.assertEqual(acc["pinned_pixels_preserved"], 1)
        self.assertEqual(acc["previous_sha256"], before)
        self.assertTrue(acc["can_undo"])
        new = self.master()
        np.testing.assert_array_equal(new[y, x], pinned[y, x])  # pinned pixel survived
        mask = np.ones(new.shape[:2], dtype=bool)
        mask[y, x] = False
        np.testing.assert_array_equal(new[mask], cand_arr[mask])  # everything else is the candidate
        src, dst = next(iter(self.comfy.recolor.items()))
        opaque = new[..., 3] >= 128
        self.assertGreater(int((new[opaque][:, :3] == dst).all(axis=-1).sum()), self.recolor_baseline[dst])
        self.assertLess(int((new[opaque][:, :3] == src).all(axis=-1).sum()), self.recolor_baseline[src])
        sc = self.get("/api/assets/hero").json()["sidecar"]
        self.assertEqual(sc["prompt"], "a crimson knight")
        self.assertEqual(sc["job"]["job_id"], job["job_id"])
        self.assertEqual(sc["seed"], 11)
        self.post("/api/assets/hero/undo")
        self.assertEqual(sha256_file(self.root / "assets/hero/master.png"), before)

    def _spy_gen(self):
        return mock.patch.object(gen, "generate_asset", wraps=gen.generate_asset)

    def test_gen_job_legacy_defaults_forwarded(self) -> None:
        self.create()
        with self._spy_gen() as spy:
            job = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "knight", "n": 1, "seed": 2}).json()
            done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        kw = spy.call_args.kwargs
        # BC7: Studio no longer forces a black outline; None lets gen apply the art type's outline policy
        self.assertEqual((kw["preset"], kw["outline_black"], kw["art_type"], kw["colors"]),
                         ("kleinedit", None, None, None))
        self.assertEqual((kw["prompt_mode"], kw["min_pose_match"]), ("auto", None))  # T1 defaults forwarded
        self.assertTrue(str(spy.call_args.args[2]).endswith("nes_crimson_hero.gpl"))
        self.assertEqual(done["result"]["art_type"], None)

    def test_gen_job_forwards_art_type_and_auto_palette(self) -> None:
        # BC20: the `tile` art type was removed (terrain is `mode8 tile`); a seamless floor is an opaque art type
        # with the explicit tiling flag. T1-5: bg "opaque" is now "keep".
        self.create("floor", archetype=None, size=[32, 32])
        body = {"asset": "floor", "prompt": "mossy stone floor", "n": 2, "seed": 5, "art_type": "scene",
                "colors": 8, "metric": "redmean", "dither": "bayer2", "tile_x": True, "bg": "keep",
                "outline_black": False}
        with self._spy_gen() as spy:
            r = self.post("/api/jobs/gen", body)
            self.assertEqual(r.status_code, 202, r.text)
            job = r.json()
            self.assertEqual(job["params"]["art_type"], "scene")
            self.assertEqual(job["params"]["colors"], 8)
            done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        args, kw = spy.call_args.args, spy.call_args.kwargs
        self.assertIsNone(args[2])  # palette_path: auto palette from colors
        self.assertEqual((kw["art_type"], kw["colors"], kw["metric"], kw["dither"]), ("scene", 8, "redmean", "bayer2"))
        # an explicit tile_x is forwarded as given, an unset tile_y as None (the art type's profile decides)
        self.assertEqual((kw["tile_x"], kw["tile_y"], kw["bg"], kw["outline_black"], kw["preset"]),
                         (True, None, "keep", False, "style"))
        res = done["result"]
        self.assertEqual((res["tile_x"], res["tile_y"], res["colors"], res["palette"]), (True, False, 8, None))
        # BC2: no res = a render size matched to the 32x32 target (~7 px per art pixel, at least 256 px)
        self.assertEqual(res["render_size"], [256, 256])
        self.assertEqual(res["render_size"], list(gen._matched_render_size(32, 32, False)))
        self.assertLessEqual(res["colors_used"], 8)
        latent = self.comfy.prompts["p0"]["latent"]["inputs"]
        self.assertEqual((latent["width"], latent["height"]), (256, 256))
        cand = _png(self.get(done["candidates"][0]["url"]).content)
        self.assertEqual(cand.shape[:2], (32, 32))

    def test_accept_auto_colors_candidate_derives_project_palette(self) -> None:
        self.create("floor", archetype=None, size=[32, 32])
        # (BC20: art_type "tile" was removed; T1-5: bg "opaque" is now "keep")
        body = {"asset": "floor", "prompt": "mossy stone floor", "n": 1, "seed": 5, "art_type": "scene",
                "colors": 8, "bg": "keep", "outline_black": False}
        job = self.post("/api/jobs/gen", body).json()
        done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        r = self.post(f"/api/jobs/{job['job_id']}/accept", {"index": 1})
        self.assertEqual(r.status_code, 200, r.text)
        acc = r.json()
        self.assertEqual(acc["palette"], "floor_auto")
        gpl = self.root / "palettes" / "floor_auto.gpl"
        self.assertTrue(gpl.is_file())
        self.assertTrue(gpl.read_text().startswith("GIMP Palette\n"))
        master = self.master("floor")
        opaque = master[..., 3] >= 128
        used = {tuple(int(v) for v in c) for c in master[opaque][:, :3]} - {(0, 0, 0)}
        pal = load_palette(str(gpl))
        self.assertEqual({tuple(int(v) for v in c) for c in pal}, used)
        lum = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in pal.tolist()]
        self.assertLessEqual(lum[0], lum[-1])  # dark -> light
        self.assertFalse([e for e in acc["lint"]["errors"] if e.get("rule") == "palette"], acc["lint"])
        asset = self.get("/api/assets/floor").json()
        self.assertEqual(asset["sidecar"]["palette"], "floor_auto")
        self.assertFalse([e for e in asset["lint"]["errors"] if e.get("rule") == "palette"], asset["lint"])

        # A palette-locked job keeps the asset's .gpl and writes no derived palette.
        self.create()
        job2 = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "knight", "n": 1, "seed": 2}).json()
        self.assertEqual(self.wait_job(job2["job_id"])["status"], "completed")
        acc2 = self.post(f"/api/jobs/{job2['job_id']}/accept", {"index": 1}).json()
        self.assertNotIn("palette", acc2)
        self.assertFalse((self.root / "palettes" / "hero_auto.gpl").exists())
        self.assertNotEqual(self.get("/api/assets/hero").json()["sidecar"].get("palette"), "hero_auto")

    def test_gen_job_uses_asset_art_type_and_scene_aspect(self) -> None:
        a = self.create("title", archetype=None, art_type="scene")
        self.assertEqual((a["size"], a["art_type"]), ([240, 135], "scene"))  # BC3
        with self._spy_gen() as spy:
            job = self.post("/api/jobs/gen", {"asset": "title", "prompt": "castle at dawn", "n": 1}).json()
            done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        kw = spy.call_args.kwargs
        self.assertEqual((kw["art_type"], kw["preset"], kw["outline_black"]), ("scene", "style", None))
        self.assertEqual(done["result"]["render_size"], [1680, 944])  # BC2: matched to 240x135
        self.assertEqual((done["result"]["metric"], done["result"]["dither"]), ("oklab", "none"))  # BC1
        text = self.comfy.prompts["p0"]["pos"]["inputs"]["text"]
        self.assertIn(gen.ART_TYPES["scene"]["prompt_hint"], text)
        # Explicit empty art_type ("auto (custom)") overrides the asset's stored art_type.
        with self._spy_gen() as spy2:
            job2 = self.post("/api/jobs/gen", {"asset": "title", "prompt": "plain sky", "preset": "style",
                                               "art_type": "", "n": 1}).json()
            done2 = self.wait_job(job2["job_id"])
        self.assertEqual(done2["status"], "completed", done2.get("error"))
        self.assertIsNone(spy2.call_args.kwargs["art_type"])

    def test_style_job_with_draft_ignores_draft_and_opaque_portrait_lints_pass(self) -> None:
        a = self.create("bust", archetype="portrait_bust", art_type="portrait")
        self.assertTrue(a["has_draft"])
        # A render the asset's palette can hold (BC4/BC6: a palette that cannot hold the render fails palette_fit),
        # drawn as a portrait is now (T1-5: keyed, then filled; round 2's gate also wants an art grid and shaded
        # values, so flat blobs covering the whole render no longer pass).
        self.comfy.render = _keyed_bust_render
        with self._spy_gen() as spy:
            job = self.post("/api/jobs/gen", {"asset": "bust", "prompt": "mechanic portrait",
                                              "preset": "style", "use_draft": True, "n": 1}).json()
            done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertIsNone(spy.call_args.kwargs["draft_path"])
        self.assertTrue(done["result"]["pass"], done["result"]["lint_errors"])
        acc = self.post(f"/api/jobs/{job['job_id']}/accept", {"index": 1}).json()
        self.assertTrue(acc["lint"]["pass"], acc["lint"]["errors"])

    def test_gen_job_rejects_bad_new_options(self) -> None:
        self.create()
        for extra in ({"art_type": "nope"}, {"colors": 0}, {"metric": "cie76"}, {"dither": "floyd"},
                      {"bg": "sky"}, {"preset": "zctrl"}, {"prompt_mode": "fancy"}, {"min_pose_match": 1.5}):
            r = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "n": 1, **extra})
            self.assertEqual(r.status_code, 400, (extra, r.text))
        self.assertEqual(self.comfy.prompts, {})

    def test_inpaint_job_respects_mask_and_pins(self) -> None:
        a = self.create()
        w, h = a["size"]
        self._setup_recolor()
        x, y, pinned = self._pin_one()
        mask = np.zeros((h, w), dtype=np.uint8)
        mask[: h // 2] = 255
        if y >= h // 2:
            mask[y, :] = 255
        r = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "new helmet", "n": 2, "seed": 3,
                                            "width": w, "height": h, "mask_b64": base64.b64encode(mask.tobytes()).decode()})
        self.assertEqual(r.status_code, 202, r.text)
        done = self.wait_job(r.json()["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual(done["kind"], "inpaint")
        self.assertEqual(done["result"]["pinned_pixels_in_mask"], 1)
        self.assertEqual(done["result"]["pinned_pixels_preserved"], 1)
        self.assertTrue(done["result"]["outside_mask_untouched"])
        self.assertTrue((self.root / done["candidates_dir"] / "mask.png").is_file())
        acc = self.post(f"/api/jobs/{done['job_id']}/accept", {}).json()  # default = chosen candidate
        self.assertEqual(acc["index"], done["result"]["chosen_index"])
        new = self.master()
        outside = mask == 0
        np.testing.assert_array_equal(new[outside], pinned[outside])
        np.testing.assert_array_equal(new[y, x], pinned[y, x])
        self.assertFalse((new == pinned).all())

        # RGBA masks + rect masks work; empty / malformed masks are 400
        rect = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "n": 1, "mask_rect": [0, 0, 4, 4]})
        self.assertEqual(rect.status_code, 202, rect.text)
        self.wait_job(rect.json()["job_id"])
        empty = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "mask_rect": [0, 0, 0, 0]})
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p"}).status_code, 400)
        bad = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "mask_b64": base64.b64encode(b"xx").decode()})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "preset": "style",
                                                         "mask_rect": [0, 0, 4, 4]}).status_code, 400)

    def test_job_validation_and_failure(self) -> None:
        self.create()
        self.assertEqual(self.post("/api/jobs/gen", {"asset": "hero", "prompt": ""}).status_code, 400)
        self.assertEqual(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "preset": "nope"}).status_code, 400)
        self.assertEqual(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "n": 99}).status_code, 400)
        self.assertEqual(self.post("/api/jobs/gen", {"asset": "ghost", "prompt": "x"}).status_code, 404)
        self.create("empty", archetype=None, size=[8, 8])
        self.assertEqual(self.post("/api/jobs/gen", {"asset": "empty", "prompt": "x", "use_draft": False}).status_code, 400)
        self.comfy.close()
        job = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "n": 1}).json()
        done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "failed")
        self.assertIn("ComfyUI not reachable", done["failure"]["msg"])
        self.assertEqual(self.post(f"/api/jobs/{job['job_id']}/accept", {}).status_code, 400)
        self.comfy = MockComfy()

    def test_cancel_job_interrupts_comfy(self) -> None:
        self.create()
        self.comfy.hold.set()
        job = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "slow", "n": 1}).json()
        deadline = time.monotonic() + 15
        while "submitted" not in (self.get(f"/api/jobs/{job['job_id']}").json()["message"] or ""):
            self.assertLess(time.monotonic(), deadline, "job never submitted")
            time.sleep(0.02)
        r = self.post(f"/api/jobs/{job['job_id']}/cancel")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "cancelled")
        self.assertEqual(self.comfy.interrupts, 1)
        self.assertTrue(r.json()["result"]["interrupted"])
        self.comfy.hold.clear()  # let the worker observe the cancellation and exit
        time.sleep(0.3)
        final = self.get(f"/api/jobs/{job['job_id']}").json()
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["candidates"], [])
        # cancelling a finished job is a no-op
        self.assertEqual(self.post(f"/api/jobs/{job['job_id']}/cancel").json()["status"], "cancelled")
        self.assertEqual(self.post("/api/jobs/nope/cancel").status_code, 404)


    # -- bug-hunt regressions ----------------------------------------------------------
    def _wait_submitted(self, job_id: str, count: int = 1) -> None:
        deadline = time.monotonic() + 15
        while len(self.comfy.prompts) < count or "submitted" not in (self.get(f"/api/jobs/{job_id}").json()["message"] or ""):
            self.assertLess(time.monotonic(), deadline, "job never submitted")
            time.sleep(0.02)
        time.sleep(0.05)  # let the last submitted event be recorded

    def test_cancel_dequeues_own_prompts_and_spares_concurrent_job(self) -> None:
        self.create()
        self.comfy.hold.set()
        self.comfy.running_override = ["someone-elses-prompt"]
        job = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "slow", "n": 2}).json()
        # BC9: candidates go to ComfyUI one at a time, so only candidate 1's prompt is queued while it waits
        self._wait_submitted(job["job_id"], 1)
        self.assertEqual(list(self.comfy.prompts), ["p0"])
        r = self.post(f"/api/jobs/{job['job_id']}/cancel")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "cancelled")
        self.assertEqual(self.comfy.interrupts, 0)  # the running prompt is not ours: never interrupt it
        self.assertFalse(r.json()["result"]["interrupted"])
        # The worker's own best-effort cleanup may dequeue the same prompt again once it observes the
        # cancellation (harmless, timing-dependent), so compare the set: only our prompt, never theirs.
        self.assertEqual(sorted(set(self.comfy.deleted)), ["p0"])
        self.assertNotIn("someone-elses-prompt", self.comfy.deleted)
        self.assertEqual(r.json()["result"]["dequeued"], ["p0"])
        self.comfy.hold.clear()  # the worker sees the cancel and stops: candidate 2 is never submitted
        time.sleep(0.3)
        self.assertEqual(list(self.comfy.prompts), ["p0"])
        self.assertEqual(self.get(f"/api/jobs/{job['job_id']}").json()["status"], "cancelled")

    def test_cancel_interrupts_only_when_own_prompt_running(self) -> None:
        self.create()
        self.comfy.hold.set()
        job = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "slow", "n": 2}).json()
        self._wait_submitted(job["job_id"], 1)  # BC9: one candidate in flight at a time
        r = self.post(f"/api/jobs/{job['job_id']}/cancel").json()
        self.assertEqual(self.comfy.interrupts, 1)  # our prompt p0 is the one executing
        self.assertTrue(r["result"]["interrupted"])
        self.assertIn("p0", self.comfy.deleted)
        self.assertEqual(r["result"]["dequeued"], ["p0"])

    def test_late_cancel_never_overwrites_completed(self) -> None:
        self.create()
        done = self.wait_job(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "x", "n": 1}).json()["job_id"])
        self.assertEqual(done["status"], "completed")
        jobs = self.app.state.studio.jobs
        self.assertEqual(jobs.cancel_job(done["job_id"])["status"], "completed")
        # A worker finishing after a cancel can't resurrect the job either.
        self.assertFalse(jobs._transition(done["job_id"], ("running",), status="failed"))
        self.assertEqual(jobs.get_job(done["job_id"])["status"], "completed")

    def test_cancel_before_worker_starts_is_not_lost(self) -> None:
        from mode8.studio.jobs import JobManager

        mgr = JobManager(comfy_url=self.comfy.url)
        try:
            job_id = mgr._register(self.project, "gen", "hero", {"prompt": "x"})
            self.assertEqual(mgr.cancel_job(job_id)["status"], "cancelled")
            calls = []
            mgr._run(job_id, lambda jid: calls.append(jid) or {})
            self.assertEqual(calls, [])  # cancelled job never starts
            self.assertEqual(mgr.get_job(job_id)["status"], "cancelled")
            # and a running->completed transition is refused after a cancel
            job2 = mgr._register(self.project, "gen", "hero", {"prompt": "x"})
            self.assertTrue(mgr._transition(job2, ("queued",), status="running"))
            mgr.cancel_job(job2)
            self.assertFalse(mgr._transition(job2, ("running",), status="completed"))
            self.assertEqual(mgr.get_job(job2)["status"], "cancelled")
        finally:
            mgr.shutdown(wait=True)

    def test_accept_respect_pins_false_takes_candidate_verbatim(self) -> None:
        self.create()
        self._setup_recolor()
        x, y, pinned = self._pin_one()
        done = self.wait_job(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "p", "n": 1, "seed": 2}).json()["job_id"])
        cand_arr = _png(self.get(done["candidates"][0]["url"]).content)
        r = self.post(f"/api/jobs/{done['job_id']}/accept", {"index": 1, "respect_pins": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["pinned_pixels_preserved"], 0)
        self.assertFalse(r.json()["respect_pins"])
        np.testing.assert_array_equal(self.master(), cand_arr)

    def test_accept_defaults_to_job_respect_pins(self) -> None:
        a = self.create()
        w, h = a["size"]
        x, y, pinned = self._pin_one()
        r = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "n": 1, "respect_pins": False,
                                            "mask_rect": [0, 0, w, h]})
        self.assertEqual(r.status_code, 202, r.text)
        done = self.wait_job(r.json()["job_id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        acc = self.post(f"/api/jobs/{done['job_id']}/accept", {}).json()
        self.assertFalse(acc["respect_pins"])
        self.assertEqual(acc["pinned_pixels_preserved"], 0)

    def test_accept_detects_concurrent_master_edit(self) -> None:
        self.create()
        self._pin_one()
        done = self.wait_job(self.post("/api/jobs/gen", {"asset": "hero", "prompt": "p", "n": 1}).json()["job_id"])
        project = self.app.state.studio.jobs._priv(done["job_id"])["project"]
        from mode8.parts import apply_pinned_pixels as real_apply

        def racing_apply(cand, current, pins):
            # An agent edit lands after the studio read the current master.
            project.save_master("hero", Image.new("RGBA", cand.size, (1, 2, 3, 255)), actor="agent")
            return real_apply(cand, current, pins)

        with mock.patch("mode8.studio.jobs.apply_pinned_pixels", side_effect=racing_apply):
            r = self.post(f"/api/jobs/{done['job_id']}/accept", {"index": 1})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertTrue(r.json()["error"]["conflict"])
        self.assertEqual(tuple(self.master()[0, 0]), (1, 2, 3, 255))  # agent edit not overwritten

    def test_inpaint_fully_pinned_mask_rejected_before_queueing(self) -> None:
        self.create()
        x, y, _ = self._pin_one()
        r = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "n": 1, "mask_rect": [x, y, x + 1, y + 1]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("every masked pixel is pinned", r.json()["error"]["msg"])
        self.assertEqual(self.comfy.prompts, {})
        self.assertEqual(self.get("/api/jobs").json()["jobs"], [])
        ok = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "p", "n": 1, "respect_pins": False,
                                             "mask_rect": [x, y, x + 1, y + 1]})
        self.assertEqual(ok.status_code, 202, ok.text)
        self.wait_job(ok.json()["job_id"])


class TestHardening(_StudioCase):
    """Host allow-listing, LAN binding, symlink escapes and sidecar digests."""

    with_comfy = False

    def test_testserver_not_a_production_host(self) -> None:
        from mode8.studio.app import LOCAL_HOSTS

        self.assertNotIn("testserver", LOCAL_HOSTS)
        app = create_app(self.root, token=TOKEN, enable_watcher=False)
        self.assertEqual(TestClient(app).get("/api/info", headers=H).status_code, 403)
        self.assertEqual(TestClient(app).get("/api/info", headers={**H, "Host": "127.0.0.1:8420"}).status_code, 200)

    def test_allowed_hosts_for_wildcard_bind(self) -> None:
        from mode8.studio import app as studio_app

        with mock.patch.object(studio_app, "_lan_addresses", return_value=["192.0.2.20", "fe80::1", "devbox"]):
            hosts, lan = studio_app.studio_allowed_hosts("0.0.0.0", ["Extra.Local"])
            self.assertEqual(lan, "192.0.2.20")
            self.assertEqual(hosts, ["extra.local", "192.0.2.20", "fe80::1", "devbox"])
            hosts6, _ = studio_app.studio_allowed_hosts("::", None)
            self.assertIn("devbox", hosts6)
        hosts, lan = studio_app.studio_allowed_hosts("127.0.0.1", ["a.lan"])
        self.assertEqual((hosts, lan), (["a.lan"], None))
        hosts, lan = studio_app.studio_allowed_hosts("10.0.0.5", None)
        self.assertEqual((hosts, lan), (["10.0.0.5"], None))
        for a in studio_app._lan_addresses():  # the real probe never yields loopback
            self.assertNotIn(a, ("127.0.0.1", "::1", "localhost"))

    def test_run_studio_lan_url_and_hosts(self) -> None:
        import contextlib as _cl
        import uvicorn

        from mode8.studio import app as studio_app

        out = io.StringIO()
        with mock.patch.object(studio_app, "_lan_addresses", return_value=["192.0.2.20", "devbox"]), \
                mock.patch.object(studio_app, "_bind_socket", return_value=mock.MagicMock()) as bind, \
                mock.patch.object(studio_app, "_serve") as run, _cl.redirect_stdout(out), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(studio_app.run_studio(self.root, host="0.0.0.0", port=9123, open_browser=False,
                                                   allow_hosts=["phone.lan"]), 0)
        self.assertEqual(bind.call_args.args, ("0.0.0.0", 9123))  # bound before the ready line is printed
        info = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertTrue(info["lan_url"].startswith("http://192.0.2.20:9123/?token="))
        self.assertTrue(info["url"].startswith("http://127.0.0.1:9123/"))
        self.assertIn("phone.lan", info["allowed_hosts"])
        app = run.call_args.args[0]
        c = TestClient(app)
        tok = {"X-Mode8-Token": info["token"]}
        for host in ("192.0.2.20:9123", "devbox:9123", "phone.lan", "127.0.0.1:9123"):
            self.assertEqual(c.get("/api/info", headers={**tok, "Host": host}).status_code, 200, host)
        self.assertEqual(c.get("/api/info", headers={**tok, "Host": "evil.example"}).status_code, 403)

    def test_cli_allow_host_flag(self) -> None:
        from mode8 import cli

        with mock.patch("mode8.studio.run_studio", return_value=0) as rs:
            self.assertEqual(cli.main(["studio", str(self.root), "--no-browser", "--host", "0.0.0.0",
                                       "--allow-host", "a.lan, b.lan"]), 0)
        self.assertEqual(rs.call_args.kwargs["allow_hosts"], ["a.lan", "b.lan"])
        self.assertEqual(rs.call_args.kwargs["host"], "0.0.0.0")

    def test_symlinked_asset_files_outside_root_rejected(self) -> None:
        self.create()
        secret = Path(self._tmp.name) / "secret.png"
        Image.new("RGBA", (4, 4), (9, 9, 9, 255)).save(secret)
        adir = self.root / "assets/hero"
        (adir / "draft.png").unlink()
        os.symlink(secret, adir / "draft.png")
        os.symlink(secret, adir / "pins.png")
        for path in ("/api/assets/hero/image/draft", "/api/assets/hero/pixels/draft", "/api/assets/hero/image/pins"):
            r = self.get(path)
            self.assertEqual(r.status_code, 400, (path, r.text))
            self.assertNotIn(secret.read_bytes(), r.content)
        r = self.post("/api/assets/hero/lint")
        self.assertEqual(r.status_code, 400, r.text)
        # A symlinked frame escaping the asset is never served or exported.
        (adir / "frames").mkdir(exist_ok=True)
        os.symlink(secret, adir / "frames/walk_0.png")
        self.assertEqual(self.get("/api/assets/hero/image/frame:walk_0").status_code, 400)

    def test_symlinked_master_outside_root_rejected(self) -> None:
        self.create()
        secret = Path(self._tmp.name) / "secret.png"
        Image.new("RGBA", (4, 4), (9, 9, 9, 255)).save(secret)
        m = self.root / "assets/hero/master.png"
        m.unlink()
        os.symlink(secret, m)
        for path in ("/api/assets/hero/image/master", "/api/assets/hero/pixels/master", "/api/assets/hero"):
            self.assertEqual(self.get(path).status_code, 400, path)

    def test_rig_frame_ignores_invalid_sidecar_digests(self) -> None:
        self.create()
        self.assertEqual(self.post("/api/assets/hero/rig", {}).status_code, 200)
        decoy = self.root / "decoy.png"
        Image.new("RGBA", (4, 4), (9, 9, 9, 255)).save(decoy)
        sc_path = self.root / "assets/hero/master.m8.json"
        sc = json.loads(sc_path.read_text())
        frame = next(iter(sc["frames"]["rig_sha256"]))
        sc["frames"]["rig_sha256"][frame] = "../../decoy"
        sc_path.write_text(json.dumps(sc))
        im = self.app.state.studio.rig_frame("hero", frame)
        with Image.open(self.root / f"assets/hero/frames/{frame}.png") as f:
            self.assertEqual(im.size, f.size)
        self.assertNotEqual(im.size, (4, 4))

    def test_parts_rig_stores_base_rig_name(self) -> None:
        self.create()
        self.assertEqual(self.post("/api/assets/hero/parts", {"mode": "default"}).status_code, 200)
        r = self.post("/api/assets/hero/rig", {})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["parts_rig"])
        self.assertEqual(r.json()["rig"], "humanoid")
        self.assertEqual(r.json()["rig_spec_name"], "humanoid_parts")
        det = self.get("/api/assets/hero").json()
        self.assertEqual(det["frames_rig"], "humanoid")
        self.assertEqual(det["sidecar"]["frames"]["rig"], "humanoid")


# ---------------------------------------------------------------------------
# WebSocket events
# ---------------------------------------------------------------------------

class TestWebSocketEvents(_StudioCase):
    def test_job_events_broadcast(self) -> None:
        self.create()
        with TestClient(self.app) as client:
            with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
                self.assertEqual(_ws_recv(ws)["type"], "hello")
                r = client.post("/api/jobs/gen", headers=H, json={"asset": "hero", "prompt": "knight", "n": 1})
                self.assertEqual(r.status_code, 202, r.text)
                jid = r.json()["job_id"]
                msg, seen = _ws_until(ws, lambda m: m.get("type") in ("job_complete", "job_error"))
                self.assertEqual(msg["type"], "job_complete", msg)
                self.assertEqual(msg["job_id"], jid)
                self.assertEqual(msg["job"]["status"], "completed")
                self.assertEqual(len(msg["job"]["candidates"]), 1)
                progress = [m for m in seen if m.get("type") == "job_progress"]
                self.assertTrue(progress)
                self.assertTrue(all(m["job_id"] == jid for m in progress))
                self.assertTrue(any(0 < m["job"]["progress"] < 1 for m in progress))

    def test_job_error_event(self) -> None:
        self.create()
        self.comfy.close()
        with TestClient(self.app) as client:
            with client.websocket_connect("/ws", headers=H) as ws:
                _ws_recv(ws)
                client.post("/api/jobs/gen", headers=H, json={"asset": "hero", "prompt": "knight", "n": 1})
                msg, _ = _ws_until(ws, lambda m: m.get("type") in ("job_complete", "job_error"))
                self.assertEqual(msg["type"], "job_error")
                self.assertIn("ComfyUI not reachable", msg["job"]["failure"]["msg"])
        self.comfy = MockComfy()


class TestFileWatcher(_StudioCase):
    enable_watcher = True
    with_comfy = False

    def test_external_edit_broadcasts_file_changed(self) -> None:
        self.create()
        with TestClient(self.app) as client:
            with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
                self.assertEqual(_ws_recv(ws)["type"], "hello")
                time.sleep(0.3)  # let the watcher start
                # an agent edits the master through the project API (outside the studio)
                arr = np.array(Image.open(self.root / "assets/hero/master.png").convert("RGBA"))
                x, y = _opaque_interior_pixel(arr)
                arr[y, x, :3] = load_palette(CRIMSON)[0]
                Mode8Project(self.root).save_master("hero", Image.fromarray(arr), actor="agent")
                msg, _ = _ws_until(ws, lambda m: m.get("type") == "file_changed"
                                   and "assets/hero/master.png" in m.get("paths", []))
                self.assertFalse(any(p.endswith(".tmp") for p in msg["paths"]))
                (self.root / "palettes" / "fresh.gpl").write_text("GIMP Palette\n1 2 3\n", encoding="utf-8")
                msg, _ = _ws_until(ws, lambda m: m.get("type") == "file_changed"
                                   and "palettes/fresh.gpl" in m.get("paths", []))
                self.assertIn("palettes/fresh.gpl", msg["paths"])
                pals = client.get("/api/palettes", headers=H).json()["palettes"]
                self.assertIn("fresh", [p["name"] for p in pals])



# ---------------------------------------------------------------------------
# v0.7: palette editor backend, scene / lighting-map exports, imported assets
# ---------------------------------------------------------------------------

class TestPaletteEditor(_StudioCase):
    with_comfy = False

    def delete(self, path: str, **kw):
        return self.client.delete(path, headers=H, **kw)

    def test_put_palette_creates_and_replaces_project_palette(self) -> None:
        r = self.put("/api/palettes/forest", {"colors": ["#204020", [40, 120, 60], "#204020", "A0E070"],
                                              "title": "Forest\nGreens"})
        self.assertEqual(r.status_code, 200, r.text)
        pal = r.json()["palette"]
        self.assertTrue(r.json()["ok"])
        self.assertEqual((pal["name"], pal["path"], pal["source"]), ("forest", "palettes/forest.gpl", "project"))
        self.assertEqual(pal["colors"], [[32, 64, 32], [40, 120, 60], [160, 224, 112]])  # deduplicated, in order
        self.assertEqual(pal["hex"], ["#204020", "#28783c", "#a0e070"])
        text = (self.root / "palettes" / "forest.gpl").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("GIMP Palette\nName: Forest Greens\n"))
        self.assertEqual([list(map(int, c)) for c in load_palette(str(self.root / "palettes" / "forest.gpl"))],
                         pal["colors"])
        listed = {p["name"]: p for p in self.get("/api/palettes").json()["palettes"]}
        self.assertEqual(listed["forest"]["colors"], pal["colors"])
        # replacing keeps the same file; assets can use it
        r = self.put("/api/palettes/forest", {"colors": ["#112233"]})
        self.assertEqual(r.json()["palette"]["colors"], [[17, 34, 51]])
        a = self.create("tree", archetype=None, palette="forest", size=[8, 8])
        self.assertEqual(a["palette_colors"], [[17, 34, 51]])
        self.assertFalse(list((self.root / "palettes").glob(".*.tmp")))

    def test_put_palette_rejects_black_and_bad_input(self) -> None:
        r = self.put("/api/palettes/p1", {"colors": ["#ff0000", "#000000"]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["msg"], "pure black #000000 is reserved for the 1px outer outline")
        self.assertEqual(self.put("/api/palettes/p1", {"colors": [[0, 0, 0]]}).status_code, 400)
        self.assertFalse((self.root / "palettes" / "p1.gpl").exists())
        for body in ({}, {"colors": []}, {"colors": "#ff0000"}, {"colors": ["#ff00"]}, {"colors": [[1, 2]]},
                     {"colors": [[1, 2, 300]]}, {"colors": [[1.5, 2, 3]]}, {"colors": [True, 1, 2]},
                     {"colors": ["#%06x" % (i + 1) for i in range(257)]}, {"colors": ["#ff0000"], "title": 5}):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self.put("/api/palettes/p1", body).status_code, 400)
        self.assertEqual(self.put("/api/palettes/p1", {"colors": ["#%06x" % (i + 1) for i in range(256)]}).status_code,
                         200)

    def test_palette_name_validation_and_path_traversal(self) -> None:
        for bad in ("..", "..%2Fsecret", "a.b", "_x", "-x", "x" * 65, "a%00b", "%2E%2E", "sp%20ace"):
            with self.subTest(name=bad):
                self.assertIn(self.put(f"/api/palettes/{bad}", {"colors": ["#ff0000"]}).status_code, (400, 404))
                self.assertIn(self.delete(f"/api/palettes/{bad}").status_code, (400, 404))
        for bad in ("../evil", "a/b", "", None, 5, "x.gpl"):
            with self.subTest(import_name=bad):
                r = self.post("/api/palettes/import", {"name": bad, "text": "255 0 0\n"})
                self.assertEqual(r.status_code, 400, r.text)
        self.assertFalse((self.root.parent / "evil.gpl").exists())
        self.assertEqual(sorted(p.name for p in (self.root / "palettes").iterdir()), [])
        # a symlinked palette file is never written through or deleted
        outside = Path(self._tmp.name) / "outside.gpl"
        outside.write_text("GIMP Palette\n1 2 3\n", encoding="utf-8")
        (self.root / "palettes" / "link.gpl").symlink_to(outside)
        self.assertEqual(self.put("/api/palettes/link", {"colors": ["#ff0000"]}).status_code, 400)
        self.assertEqual(self.delete("/api/palettes/link").status_code, 400)
        self.assertEqual(outside.read_text(encoding="utf-8"), "GIMP Palette\n1 2 3\n")

    def test_bundled_palette_fork_is_project_local(self) -> None:
        bundled = Path(CRIMSON)
        before = bundled.read_bytes()
        r = self.put("/api/palettes/nes_crimson_hero", {"colors": ["#123456", "#abcdef"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(bundled.read_bytes(), before)
        listed = {p["name"]: p for p in self.get("/api/palettes").json()["palettes"]}
        self.assertEqual(listed["nes_crimson_hero"]["source"], "project")
        self.assertEqual(listed["nes_crimson_hero"]["colors"], [[18, 52, 86], [171, 205, 239]])
        # deleting the fork restores the bundled palette; the bundled one itself cannot be deleted.
        # The fork shadows the project default palette, so it is "in use" and needs force.
        r = self.delete("/api/palettes/nes_crimson_hero")
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["used_by"], ["<project default>"])
        self.assertEqual(self.client.request("DELETE", "/api/palettes/nes_crimson_hero", headers=H, json={"force": True}).status_code, 200)
        listed = {p["name"]: p for p in self.get("/api/palettes").json()["palettes"]}
        self.assertEqual(listed["nes_crimson_hero"]["source"], "bundled")
        r = self.delete("/api/palettes/nes_crimson_hero")
        self.assertEqual(r.status_code, 404)
        self.assertIn("not a project palette", r.json()["error"]["msg"])
        self.assertEqual(bundled.read_bytes(), before)

    def test_import_palette_gpl_and_hex(self) -> None:
        gpl = ("GIMP Palette\nName: Dusk Tones\nColumns: 4\n# comment\n"
               "  0   0   0\tOutline\n 30  20  60\tdeep\n200 100  50 warm\n 30  20  60\tdupe\n0 0 0\n")
        r = self.post("/api/palettes/import", {"name": "dusk", "text": gpl})
        self.assertEqual(r.status_code, 201, r.text)
        res = r.json()
        self.assertEqual((res["ok"], res["dropped_black"]), (True, 2))
        self.assertEqual(res["palette"]["colors"], [[30, 20, 60], [200, 100, 50]])
        self.assertTrue((self.root / "palettes" / "dusk.gpl").read_text(encoding="utf-8")
                        .startswith("GIMP Palette\nName: Dusk Tones\n"))
        r = self.post("/api/palettes/import", {"name": "hexy", "text": "#ff8800\n00ff88\n#000000\n  #0088FF  blue\n"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["dropped_black"], 1)
        self.assertEqual(r.json()["palette"]["hex"], ["#ff8800", "#00ff88", "#0088ff"])
        self.assertEqual(r.json()["palette"]["title"], "hexy")
        for body in ({"name": "e1", "text": "GIMP Palette\n0 0 0\n"}, {"name": "e2", "text": "nothing here"},
                     {"name": "e3"}, {"name": "e4", "text": ""}, {"name": "e5", "text": 12},
                     {"name": "e6", "text": "300 0 0\n"},
                     {"name": "e7", "text": "\n".join("%d %d 1" % (i % 256, i // 256) for i in range(1, 300))},
                     {"name": "e8", "text": "1 2 3\n" + "#" * (256 * 1024)}):
            with self.subTest(name=body["name"]):
                self.assertEqual(self.post("/api/palettes/import", body).status_code, 400)
                self.assertFalse((self.root / "palettes" / f"{body['name']}.gpl").exists())

    def test_delete_palette(self) -> None:
        self.put("/api/palettes/old", {"colors": ["#ff0000"]})
        self.create("rock", archetype=None, palette="old", size=[8, 8])
        r = self.delete("/api/palettes/old")  # still assigned to an asset -> 409, nothing deleted
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["used_by"], ["rock"])
        self.assertIn('"force": true', r.json()["error"]["msg"])
        self.assertTrue((self.root / "palettes" / "old.gpl").exists())
        r = self.client.request("DELETE", "/api/palettes/old", headers=H, json={"force": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"ok": True, "deleted": "old", "used_by": ["rock"]})
        self.assertFalse((self.root / "palettes" / "old.gpl").exists())
        self.assertEqual(self.delete("/api/palettes/old").status_code, 404)
        self.assertEqual(self.client.delete("/api/palettes/old").status_code, 401)  # token still required

    def test_delete_palette_in_use_requires_force(self) -> None:
        self.put("/api/palettes/moss", {"colors": ["#336633"]})
        self.create("tree", archetype=None, palette="moss", size=[8, 8])
        self.create("bush", archetype=None, palette="moss", size=[8, 8])
        r = self.delete("/api/palettes/moss")
        self.assertEqual(r.status_code, 409, r.text)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertEqual(sorted(body["error"]["used_by"]), ["bush", "tree"])
        self.assertIn("'moss' is still used by", body["error"]["msg"])
        for q in ("?force=0", "?force=no", "?force="):
            self.assertEqual(self.delete(f"/api/palettes/moss{q}").status_code, 409, q)
        self.assertTrue((self.root / "palettes" / "moss.gpl").is_file())
        # force via JSON body
        r = self.client.request("DELETE", "/api/palettes/moss", headers=H, json={"force": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"ok": True, "deleted": "moss", "used_by": ["bush", "tree"]})
        self.assertFalse((self.root / "palettes" / "moss.gpl").exists())
        # a ?force= query is ignored (force is a body field); an unused palette deletes without force
        self.put("/api/palettes/moss", {"colors": ["#336633"]})
        self.assertEqual(self.client.request("DELETE", "/api/palettes/moss", headers=H, json={"force": True}).status_code, 200)
        self.put("/api/palettes/spare", {"colors": ["#123123"]})
        r = self.delete("/api/palettes/spare")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"ok": True, "deleted": "spare", "used_by": []})
        # a malformed DELETE body is a 400, not a silent delete
        self.put("/api/palettes/spare", {"colors": ["#123123"]})
        r = self.client.request("DELETE", "/api/palettes/spare", headers={**H, "Content-Type": "application/json"},
                                content=b"{nope")
        self.assertEqual(r.status_code, 400)
        self.assertTrue((self.root / "palettes" / "spare.gpl").is_file())

    def test_delete_project_default_palette_requires_force(self) -> None:
        cfg = (self.root / "mode8.toml").read_text(encoding="utf-8")
        self.put("/api/palettes/house", {"colors": ["#aa5500"]})
        (self.root / "mode8.toml").write_text(
            cfg.replace('default_palette = "nes_crimson_hero"', 'default_palette = "house"'), encoding="utf-8")
        self.assertEqual(Mode8Project(self.root).load_config()["default_palette"], "house")
        r = self.delete("/api/palettes/house")
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["used_by"], ["<project default>"])
        r = self.client.request("DELETE", "/api/palettes/house", headers=H, json={"force": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["used_by"], ["<project default>"])

    def test_palette_changed_broadcast(self) -> None:
        with TestClient(self.app) as client:
            with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
                self.assertEqual(_ws_recv(ws)["type"], "hello")
                r = client.put("/api/palettes/live", headers=H, json={"colors": ["#ff0000"]})
                self.assertEqual(r.status_code, 200, r.text)
                msg, _ = _ws_until(ws, lambda m: m.get("type") == "palette_changed")
                self.assertEqual(msg, {"type": "palette_changed", "name": "live", "action": "saved"})
                r = client.post("/api/palettes/import", headers=H, json={"name": "live2", "text": "1 2 3\n"})
                self.assertEqual(r.status_code, 201, r.text)
                msg, _ = _ws_until(ws, lambda m: m.get("type") == "palette_changed")
                self.assertEqual((msg["name"], msg["action"]), ("live2", "imported"))
                self.assertEqual(client.delete("/api/palettes/live", headers=H).status_code, 200)
                msg, _ = _ws_until(ws, lambda m: m.get("type") == "palette_changed")
                self.assertEqual((msg["name"], msg["action"]), ("live", "deleted"))
                # a rejected save broadcasts nothing
                self.assertEqual(client.put("/api/palettes/x", headers=H, json={"colors": ["#000000"]}).status_code, 400)
                ws.send_text(json.dumps({"type": "ping", "t": 1}))
                msg, seen = _ws_until(ws, lambda m: m.get("type") == "pong")
                self.assertFalse([m for m in seen if m.get("type") == "palette_changed"])


class TestSceneAndLightingExport(_StudioCase):
    with_comfy = False

    def test_info_lists_new_formats(self) -> None:
        fmts = self.get("/api/info").json()["export_formats"]
        for f in ("godot_scene", "normal", "emission", "aseprite"):
            self.assertIn(f, fmts)

    def test_export_scene_and_maps_with_parts(self) -> None:
        self.create()
        self.assertEqual(self.post("/api/assets/hero/parts", {}).status_code, 200)
        self.assertEqual(self.post("/api/assets/hero/rig", {}).status_code, 200)
        r = self.post("/api/assets/hero/export", {"formats": ["atlas", "godot_scene", "normal", "emission"],
                                                  "bevel": 1.5, "levels": 4})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        for key in ("atlas_png", "atlas_json", "godot_tres", "godot_tscn", "normal_atlas", "canvas_texture",
                    "emission_atlas", "emission_shader", "emission_material"):
            self.assertIn(key, res["paths"])
            got = self.get(res["urls"][key])
            self.assertEqual(got.status_code, 200, key)
        self.assertTrue(res["paths"]["godot_tscn"].endswith("exports/hero/hero.tscn"))
        tscn = self.get(res["urls"]["godot_tscn"])
        self.assertTrue(tscn.headers["content-type"].startswith("text/plain"))
        self.assertIn("AnimatedSprite2D", tscn.text)
        shader = self.get(res["urls"]["emission_shader"])
        self.assertTrue(shader.headers["content-type"].startswith("text/plain"))
        self.assertIn("shader_type", shader.text)
        meta = json.loads((self.root / res["paths"]["atlas_json"]).read_text(encoding="utf-8"))
        self.assertIn("boxes", meta)
        self.assertEqual(len(res["godot_scene"]["pivot"]), 2)
        self.assertIn("emissive_pixels", res["maps"])

    def test_parts_forwarded_only_for_parts_aware_formats(self) -> None:
        self.create()
        self.post("/api/assets/hero/parts", {})
        import mode8.studio.app as app_mod

        with mock.patch.object(app_mod, "export_sprites", wraps=app_mod.export_sprites) as spy:
            self.assertEqual(self.post("/api/assets/hero/export", {"formats": ["atlas"]}).status_code, 200)
            self.assertNotIn("parts", spy.call_args.kwargs)
            self.assertEqual(self.post("/api/assets/hero/export", {"formats": ["godot_scene"]}).status_code, 200)
            kw = spy.call_args.kwargs
        self.assertTrue(kw["parts"].endswith("assets/hero/parts.png"))
        self.assertIsInstance(kw["parts_legend"], dict)
        self.assertEqual(kw["facing"], "right")
        self.assertEqual(kw["master"].size, tuple(self.get("/api/assets/hero").json()["size"]))
        self.assertEqual(self.post("/api/assets/hero/export", {"formats": ["normal"], "emissive": 5}).status_code, 400)

    def test_imported_sheet_is_a_regular_studio_asset(self) -> None:
        from mode8.importer import import_to_project

        sheet = Image.new("RGBA", (48, 16), (0, 0, 0, 0))
        for i, col in enumerate([(200, 40, 40), (40, 160, 60), (60, 80, 220)]):
            for y in range(3, 13):
                for x in range(3 + i, 12):
                    sheet.putpixel((16 * i + x, y), (*col, 255))
        src = Path(self._tmp.name) / "sheet.png"
        sheet.save(src)
        res = import_to_project(str(src), str(self.root), "slime", frame_names=["idle", "hop_0", "hop_1"])
        self.assertFalse(res["project_initialized"])
        a = self.get("/api/assets/slime").json()
        self.assertEqual(a["palette"], "slime")
        self.assertEqual([f["name"] for f in a["frames"]], ["hop_0", "hop_1", "idle"])
        pals = {p["name"]: p for p in self.get("/api/palettes").json()["palettes"]}
        self.assertEqual(pals["slime"]["source"], "project")
        r = self.post("/api/assets/slime/export", {"formats": ["atlas", "godot"]})
        self.assertEqual(set(r.json()["animations"]), {"idle", "hop"})


class TestVersion(unittest.TestCase):
    def test_version_matches_pyproject(self) -> None:
        import re as _re

        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        m = _re.search(r'^version = "([^"]+)"', pyproject, _re.M)
        if m is not None:
            self.assertEqual(m.group(1), __version__)


if __name__ == "__main__":
    unittest.main()
