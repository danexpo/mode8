"""End-to-end tests of the Studio front end in a real headless Chromium.

A live Studio server (uvicorn on an ephemeral loopback port, temporary project) is opened at
``/?token=...&selftest=1``. The ``selftest`` flag makes the page expose ``window.__mode8`` so the
tests read editor state directly; every user action still goes through the real DOM (button
clicks, pointer events on the canvas, key presses) and every result is checked against the server.

Skipped cleanly when Chromium, ``websockets`` or the ``studio`` extra is not installed.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_harness import BrowserSession, find_browser, skip_without_browser  # noqa: E402

try:  # the optional studio extra
    import uvicorn
    from uvicorn.config import WS_PROTOCOLS

    from mode8.project import Mode8Project, init_project
    from mode8.studio.app import create_app

    HAVE_STUDIO = True
except Exception:  # pragma: no cover - exercised only without the studio extra
    HAVE_STUDIO = False

TOKEN = "e2e-session-token"
M = "window.__mode8"
CLEAR = [0, 0, 0, 0]
BODY = (200, 60, 60, 255)
ORPHAN = (60, 200, 90, 255)


def _block_sprite(size: int = 16, lo: int = 5, hi: int = 11) -> np.ndarray:
    """A transparent canvas with one solid block: lint-quiet enough, and easy to reason about."""
    arr = np.zeros((size, size, 4), dtype=np.uint8)
    arr[lo:hi, lo:hi] = BODY
    return arr


class LiveStudio:
    """The Studio ASGI app served by uvicorn on ``127.0.0.1:<ephemeral port>`` in a daemon thread."""

    def __init__(self, root: Path) -> None:
        # An unreachable generation-backend address keeps the AI doctor check hermetic and instant.
        self.app = create_app(root, token=TOKEN, enable_watcher=False, comfy_url="http://127.0.0.1:9")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        ws = "websockets-sansio" if "websockets-sansio" in WS_PROTOCOLS else "auto"
        config = uvicorn.Config(self.app, log_level="error", lifespan="on", ws=ws, access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                self.close()
                raise RuntimeError("the studio server did not start")
            time.sleep(0.02)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def url(self, asset: str) -> str:
        return f"{self.base}/?token={TOKEN}&selftest=1&asset={asset}"

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"X-Mode8-Token": TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as res:
            return json.loads(res.read())

    def pixels(self, asset: str, kind: str = "master") -> tuple[np.ndarray, str]:
        """``(H x W x 4 array, sha256)`` of one pixel layer, straight from the server."""
        r = self.request("GET", f"/api/assets/{asset}/pixels/{kind}")
        arr = np.frombuffer(base64.b64decode(r["rgba_b64"]), dtype=np.uint8)
        return arr.reshape(r["height"], r["width"], 4).copy(), r["sha256"]

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        try:
            self.sock.close()
        except OSError:
            pass
        self.app.state.studio.jobs.shutdown(wait=False)


@unittest.skipUnless(HAVE_STUDIO, "the studio extra (starlette, uvicorn) is not installed")
@unittest.skipUnless(find_browser(), "no Chromium/Chrome binary found (set CHROMIUM_BIN)")
@skip_without_browser
class StudioEndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="e2e")
        self.project = Mode8Project(self.root)
        self.studio = LiveStudio(self.root)
        self.addCleanup(self.studio.close)
        # A headless test browser has no business on the desktop session bus. Kept off it, Chromium
        # cannot stall on a desktop service (proxy settings, keyring) before its first HTTP request.
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "disabled:"}):
            self.b = BrowserSession(viewport=(1400, 900))
        self.addCleanup(self.b.close)

    # -- helpers -------------------------------------------------------------------

    def make_asset(self, name: str, arr: np.ndarray) -> None:
        self.project.create_asset(name, master=Image.fromarray(arr, "RGBA"), actor="human")

    def open(self, asset: str) -> None:
        self.b.goto(self.studio.url(asset))
        self.b.wait_for(f"!!{M}", timeout=15)
        self.b.evaluate(f"{M}.ready", timeout=30)
        self.assertEqual(self.js(f"{M}.S.name"), asset)
        self.settle()

    def js(self, expr: str):
        return self.b.evaluate(expr)

    def settle(self) -> None:
        """Wait until saves, layer requests and their follow-up reloads have come to rest."""
        self.b.evaluate(f"{M}.settle()", timeout=30)

    def click(self, selector: str) -> None:
        """Click the first match once it exists and is enabled (a busy button re-enables when its action ends)."""
        self.b.wait_for(f"(() => {{ const el = document.querySelector({json.dumps(selector)});"
                        " if (!el || el.disabled) return false; el.click(); return true; })()", timeout=10)

    def paint(self, x: int, y: int) -> None:
        """One real pointer press + release on sprite pixel (x, y) of the canvas."""
        cx, cy = self.js(f"{M}.pixelToClient({x}, {y})")
        for kind, buttons in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 0)):
            self.b.send("Input.dispatchMouseEvent", {"type": kind, "x": cx, "y": cy, "button":
                        "none" if kind == "mouseMoved" else "left", "buttons": buttons, "clickCount": 1})

    def ctrl_z(self) -> None:
        """A real Ctrl+Z key press; returns once the undo it started has fully landed in the editor."""
        self.settle()
        key = {"modifiers": 2, "key": "z", "code": "KeyZ", "windowsVirtualKeyCode": 90}
        self.b.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **key})
        self.b.send("Input.dispatchKeyEvent", {"type": "keyUp", **key})
        self.settle()

    def double_click(self, selector: str) -> None:
        """A real double click (two presses, the second with clickCount 2) on the middle of an element."""
        x, y = self.js(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                       " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        self.b.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0})
        for count in (1, 2):
            for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
                self.b.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left",
                                                         "buttons": buttons, "clickCount": count})

    def press(self, key: str, code: int) -> None:
        event = {"key": key, "code": key, "windowsVirtualKeyCode": code}
        self.b.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **event})
        self.b.send("Input.dispatchKeyEvent", {"type": "keyUp", **event})

    def server_stack(self, asset: str) -> list[dict]:
        return self.studio.request("GET", f"/api/assets/{asset}/layers")["layers"]

    def buffer_px(self, kind: str, x: int, y: int) -> list[int] | None:
        """RGBA of one pixel of an editor buffer (``master``, ``pins``, ``layer:<id>``)."""
        return self.js(f"(() => {{ const L = {M}.S.layers[{json.dumps(kind)}]; if (!L) return null;"
                       f" const o = ({y} * L.w + {x}) * 4; return Array.from(L.data.slice(o, o + 4)); }})()")

    def shown_px(self, x: int, y: int) -> list[int]:
        """RGBA of the pixel the Master tab actually displays (flattened master or live composite)."""
        return self.js(f"(() => {{ const L = {M}.viewLayer(); const o = ({y} * L.w + {x}) * 4;"
                       " return Array.from(L.data.slice(o, o + 4)); })()")

    def rows(self) -> list[str]:
        return self.js("[...document.querySelectorAll('#layer-list [data-layer-id]')].map((r) => r.dataset.layerId)")

    def assert_clean_page(self) -> None:
        """No uncaught exception, no console.error and no error toast on the page."""
        self.js("1")   # drain pending CDP events into the session
        thrown = [ev for ev in self.b._events if ev.get("method") == "Runtime.exceptionThrown"]
        self.assertEqual(thrown, [], "uncaught exception in the page")
        self.assertEqual([c for c in self.b.console if c.get("type") == "error"], [], "console.error in the page")
        self.assertEqual(self.js("[...document.querySelectorAll('.toast.error')].map((t) => t.textContent)"), [])

    # -- 1. layers -------------------------------------------------------------------

    def test_layer_add_paint_hide_show_and_undo_back(self):
        self.make_asset("hero", _block_sprite())
        _, start_sha = self.studio.pixels("hero")
        self.open("hero")
        px = (2, 2)   # outside the block: transparent on the base artwork

        # A flat asset: one implicit layer, the Master tab edits master.png itself.
        self.assertIsNone(self.js(f"{M}.S.stack"))
        self.assertEqual(self.js(f"{M}.editKind()"), "master")
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.js("document.querySelector('#layer-empty').hidden"))
        self.assertFalse(self.js("document.querySelector('#btn-layer-add').disabled"))
        self.assertTrue(self.js("document.querySelector('#btn-layers-flatten').disabled"))

        # + : the artwork becomes "Base" and a blank layer lands on top, active.
        self.click("#btn-layer-add")
        self.b.wait_for(f"({M}.S.stack || []).length === 2")
        self.settle()
        stack = self.js(f"{M}.S.stack")
        self.assertEqual([l["id"] for l in stack], ["base", "layer-1"], "stored bottom -> top")
        self.assertEqual(self.rows(), ["layer-1", "base"], "listed top -> bottom")
        new = "layer:layer-1"
        self.assertEqual(self.js(f"{M}.S.activeLayerId"), "layer-1")
        self.assertEqual(self.js(f"{M}.editKind()"), new)
        self.assertEqual(self.js("document.querySelector('#layer-list [aria-selected=\"true\"]').dataset.layerId"), "layer-1")
        self.assertTrue(self.js("document.querySelector('#layer-empty').hidden"))
        self.assertEqual(self.buffer_px("master", *px), CLEAR)
        server_layers = self.studio.request("GET", "/api/assets/hero/layers")["layers"]
        self.assertEqual([l["id"] for l in server_layers], ["base", "layer-1"])

        # Paint one pixel with the pencil: it lands on the new layer only, and the master follows.
        ink = self.js(f"{M}.S.primary")
        self.assertEqual(len(ink), 3)
        painted = [*ink, 255]
        self.paint(*px)
        self.settle()
        self.assertEqual(self.buffer_px(new, *px), painted)
        self.assertEqual(self.buffer_px("layer:base", *px), CLEAR, "the base layer is untouched")
        self.assertEqual(self.buffer_px("master", *px), painted, "the master buffer was re-read after the save")
        self.assertEqual(self.shown_px(*px), painted)
        self.assertTrue(self.js(f"{M}.viewLayer() === {M}.S.layers.master"),
                        "once saved, the canvas shows the server's own flattening again")
        master, _ = self.studio.pixels("hero")
        self.assertEqual(master[px[1], px[0]].tolist(), painted)
        layer, layer_sha = self.studio.pixels("hero", new)
        self.assertEqual(layer[px[1], px[0]].tolist(), painted)
        self.assertEqual(int((layer[..., 3] > 0).sum()), 1, "exactly one pixel on the new layer")
        self.assertEqual(self.js(f"{M}.S.layers[{json.dumps(new)}].sha"), layer_sha)
        base, _ = self.studio.pixels("hero", "layer:base")
        self.assertTrue(np.array_equal(base, _block_sprite()))

        # Eye off: the layer stops contributing, so the master pixel changes back.
        self.click('[data-layer-id="layer-1"] .layer-eye')
        self.b.wait_for(f"{M}.S.stack[1].visible === false")
        self.settle()
        self.assertEqual(self.js('document.querySelector(\'[data-layer-id="layer-1"] .layer-eye\').getAttribute("aria-pressed")'), "false")
        self.assertEqual(self.buffer_px("master", *px), CLEAR)
        self.assertEqual(self.shown_px(*px), CLEAR)
        self.assertEqual(self.studio.pixels("hero")[0][px[1], px[0]].tolist(), CLEAR)
        self.assertEqual(self.buffer_px(new, *px), painted, "hiding keeps the layer's pixels")

        # Eye on again: the pixel is back.
        self.click('[data-layer-id="layer-1"] .layer-eye')
        self.b.wait_for(f"{M}.S.stack[1].visible === true")
        self.settle()
        self.assertEqual(self.buffer_px("master", *px), painted)
        self.assertEqual(self.studio.pixels("hero")[0][px[1], px[0]].tolist(), painted)

        # Ctrl+Z four times walks back: show, hide, paint, add layer.
        self.ctrl_z()
        self.b.wait_for(f"{M}.S.stack && {M}.S.stack[1].visible === false")
        self.settle()
        self.assertEqual(self.buffer_px("master", *px), CLEAR)
        self.ctrl_z()
        self.b.wait_for(f"{M}.S.stack && {M}.S.stack[1].visible === true")
        self.settle()
        self.assertEqual(self.buffer_px("master", *px), painted)
        self.ctrl_z()
        self.b.wait_for(f"{M}.S.layers.master.data[({px[1]} * {M}.S.layers.master.w + {px[0]}) * 4 + 3] === 0")
        self.settle()
        self.assertEqual(self.buffer_px(new, *px), CLEAR, "the stroke is gone from the layer")
        self.assertEqual(len(self.js(f"{M}.S.stack")), 2)
        self.ctrl_z()
        self.b.wait_for(f"{M}.S.stack === null")
        self.settle()
        self.assertEqual(self.js(f"{M}.editKind()"), "master")
        self.assertIsNone(self.js(f"{M}.S.activeLayerId"))
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.js(f"Object.keys({M}.S.layers).filter((k) => k.startsWith('layer:'))"), [])
        master, sha = self.studio.pixels("hero")
        self.assertEqual(sha, start_sha, "master.png is byte-identical to the start")
        self.assertTrue(np.array_equal(master, _block_sprite()))
        self.assertEqual(self.js(f"{M}.S.layers.master.sha"), start_sha)
        self.assertIsNone(self.studio.request("GET", "/api/assets/hero/layers")["layers"])
        self.assert_clean_page()

    def test_layer_rename_opacity_reorder_duplicate_merge_delete_flatten(self):
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.click("#btn-layer-add")
        self.b.wait_for(f"({M}.S.stack || []).length === 2")
        self.settle()
        name_of = lambda lid: f'[data-layer-id="{lid}"] .layer-name'   # noqa: E731
        field = "#layer-list .layer-name-input"
        px = (7, 7)   # inside the block: an opaque pixel of the base layer
        ink = self.js(f"{M}.S.primary")
        self.paint(*px)
        self.settle()
        self.assertEqual(self.buffer_px("master", *px), [*ink, 255])

        # Rename: double-click the name of a row that is not active yet, type, Enter saves.
        self.double_click(name_of("base"))
        self.b.wait_for(f"!!document.querySelector({json.dumps(field)})")
        self.assertEqual(self.js(f"{M}.S.activeLayerId"), "base", "the first click of the pair activates the row")
        self.assertEqual(self.js(f"document.querySelector({json.dumps(field)}).value"), "Base")
        self.assertTrue(self.js(f"document.activeElement === document.querySelector({json.dumps(field)})"))
        self.b.send("Input.insertText", {"text": "Body color"})   # replaces the selected old name
        self.press("Enter", 13)
        self.b.wait_for(f"{M}.S.stack[0].name === 'Body color'")
        self.settle()
        self.assertIsNone(self.js(f"document.querySelector({json.dumps(field)})"))
        self.assertEqual(self.js(f"document.querySelector({json.dumps(name_of('base'))}).textContent"), "Body color")
        self.assertEqual(self.server_stack("hero")[0]["name"], "Body color")

        # Esc cancels: nothing is sent, the old name stays.
        self.double_click(name_of("base"))
        self.b.wait_for(f"!!document.querySelector({json.dumps(field)})")
        self.b.send("Input.insertText", {"text": "Discarded"})
        self.press("Escape", 27)
        self.b.wait_for(f"!document.querySelector({json.dumps(field)})")
        self.settle()
        self.assertEqual(self.js(f"document.querySelector({json.dumps(name_of('base'))}).textContent"), "Body color")
        self.assertEqual(self.server_stack("hero")[0]["name"], "Body color")

        # Opacity: dragging previews live (a browser-side composite), releasing commits; the saved
        # master then matches that preview bit for bit.
        slider = '[data-layer-id="layer-1"] .layer-opacity'
        self.assertEqual(self.js(f"[document.querySelector({json.dumps(slider)}).min, document.querySelector({json.dumps(slider)}).max,"
                                 f" document.querySelector({json.dumps(slider)}).value]"), ["0", "255", "255"])
        self.js(f"(() => {{ const el = document.querySelector({json.dumps(slider)}); el.value = '128';"
                " el.dispatchEvent(new Event('input', { bubbles: true })); })()")
        preview = self.shown_px(*px)
        self.assertEqual(preview[3], 255)
        self.assertNotIn(preview, ([*ink, 255], list(BODY)), "half-opaque ink over the block is a blend of the two")
        self.assertEqual(self.js('document.querySelector(\'[data-layer-id="layer-1"] .layer-opacity-out\').textContent'), "50%")
        self.assertEqual(self.server_stack("hero")[1]["opacity"], 255, "nothing is sent while dragging")
        self.js(f"document.querySelector({json.dumps(slider)}).dispatchEvent(new Event('change', {{ bubbles: true }}))")
        self.b.wait_for(f"{M}.S.stack[1].opacity === 128")
        self.settle()
        self.assertEqual(self.server_stack("hero")[1]["opacity"], 128)
        self.assertEqual(self.studio.pixels("hero")[0][px[1], px[0]].tolist(), preview)
        self.assertEqual(self.buffer_px("master", *px), preview)
        self.assertEqual(self.js(f"document.querySelector({json.dumps(slider)}).value"), "128")

        # Down / Up reorder the active layer; the list is always top -> bottom.
        self.click('[data-layer-id="layer-1"]')
        self.b.wait_for(f"{M}.S.activeLayerId === 'layer-1'")
        self.assertTrue(self.js("document.querySelector('#btn-layer-up').disabled"), "already on top")
        self.click("#btn-layer-down")
        self.b.wait_for(f"{M}.S.stack[0].id === 'layer-1'")
        self.settle()
        self.assertEqual(self.rows(), ["base", "layer-1"])
        self.assertEqual([l["id"] for l in self.server_stack("hero")], ["layer-1", "base"])
        self.assertEqual(self.studio.pixels("hero")[0][px[1], px[0]].tolist(), list(BODY), "the block now covers the ink")
        self.assertTrue(self.js("document.querySelector('#btn-layer-down').disabled"), "already at the bottom")
        self.assertTrue(self.js("document.querySelector('#btn-layer-merge').disabled"), "nothing below to merge into")
        self.click("#btn-layer-up")
        self.b.wait_for(f"{M}.S.stack[1].id === 'layer-1'")
        self.settle()
        self.assertEqual(self.rows(), ["layer-1", "base"])
        self.assertEqual(self.studio.pixels("hero")[0][px[1], px[0]].tolist(), preview)

        # Dup copies the active layer just above itself and activates the copy.
        self.click("#btn-layer-dup")
        self.b.wait_for(f"({M}.S.stack || []).length === 3")
        self.settle()
        self.assertEqual(self.rows(), ["layer-1-copy", "layer-1", "base"])
        self.assertEqual(self.js(f"{M}.S.activeLayerId"), "layer-1-copy")
        self.assertEqual(self.buffer_px("layer:layer-1-copy", *px), [*ink, 255])
        self.assertEqual(self.buffer_px("master", *px), self.studio.pixels("hero")[0][px[1], px[0]].tolist())

        # Merge folds the active layer into the one below, which becomes active.
        self.click("#btn-layer-merge")
        self.b.wait_for(f"({M}.S.stack || []).length === 2")
        self.settle()
        self.assertEqual(self.rows(), ["layer-1", "base"])
        self.assertEqual(self.js(f"{M}.S.activeLayerId"), "layer-1")
        merged = self.studio.pixels("hero")[0][px[1], px[0]].tolist()
        self.assertEqual(self.buffer_px("master", *px), merged)
        self.assertEqual(self.shown_px(*px), merged)

        # Del removes the active layer; the last layer can never be deleted.
        self.click("#btn-layer-del")
        self.b.wait_for(f"({M}.S.stack || []).length === 1")
        self.settle()
        self.assertEqual(self.rows(), ["base"])
        self.assertEqual(self.js(f"{M}.S.activeLayerId"), "base")
        self.assertEqual(self.studio.pixels("hero")[0][px[1], px[0]].tolist(), list(BODY))
        self.assertTrue(self.js("document.querySelector('#btn-layer-del').disabled"))

        # Flatten drops the stack and keeps the picture.
        _, sha = self.studio.pixels("hero")
        self.click("#btn-layers-flatten")
        self.b.wait_for(f"{M}.S.stack === null")
        self.settle()
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.js(f"{M}.editKind()"), "master")
        self.assertIsNone(self.server_stack("hero"))
        self.assertEqual(self.studio.pixels("hero")[1], sha)
        self.assertEqual(self.js(f"{M}.S.layers.master.sha"), sha)
        self.assert_clean_page()

    # -- 2. atomic wrap-shift ---------------------------------------------------------

    def test_offset_half_then_one_undo_restores_master_and_pins(self):
        rng = np.random.default_rng(8)
        tile = np.zeros((8, 8, 4), dtype=np.uint8)
        tile[..., :3] = rng.integers(40, 255, size=(8, 8, 3), dtype=np.uint8)   # no two rows / columns alike
        tile[..., 3] = 255
        self.make_asset("tile", tile)
        pins = np.zeros((8, 8, 4), dtype=np.uint8)
        for x, y in ((0, 0), (1, 0), (6, 2), (3, 7)):
            pins[y, x] = (255, 255, 255, 255)
        self.studio.request("PUT", "/api/assets/tile/pixels/pins", {
            "width": 8, "height": 8, "rgba_b64": base64.b64encode(pins.tobytes()).decode(), "actor": "human"})
        master0, master_sha0 = self.studio.pixels("tile")
        pins0, pins_sha0 = self.studio.pixels("tile", "pins")
        self.assertTrue(np.array_equal(pins0, pins))
        history0 = self.studio.request("GET", "/api/assets/tile/history?limit=200")["history"]

        self.open("tile")
        self.click("#tg-pins")    # load the pins buffer, so the editor's copy can be checked too
        self.click("#tg-tiled")   # the tiled view offers the wrap-shift controls
        self.b.wait_for(f"!!{M}.S.layers.pins && !!document.querySelector('#btn-offset-half')")
        self.assertEqual(self.js(f"{M}.S.layers.pins.sha"), pins_sha0)

        self.click("#btn-offset-half")
        self.b.wait_for(f"{M}.S.detail.master_sha256 !== {json.dumps(master_sha0)}")
        self.settle()
        master1, master_sha1 = self.studio.pixels("tile")
        pins1, pins_sha1 = self.studio.pixels("tile", "pins")
        self.assertTrue(np.array_equal(master1, np.roll(master0, (4, 4), axis=(0, 1))), "master shifted by half")
        self.assertTrue(np.array_equal(pins1, np.roll(pins0, (4, 4), axis=(0, 1))), "pins travel with the pixels")
        self.assertEqual(int((pins1[..., 3] > 0).sum()), 4, "a shift pins nothing new")
        self.assertEqual(self.js(f"{M}.S.layers.master.sha"), master_sha1)
        self.assertEqual(self.js(f"{M}.S.layers.pins.sha"), pins_sha1)
        history1 = self.studio.request("GET", "/api/assets/tile/history?limit=200")["history"]
        self.assertEqual(len(history1), len(history0) + 1, "the shift is ONE journal entry")
        self.assertEqual({e["id"] for e in history1} - {e["id"] for e in history0},
                         {e["id"] for e in history1 if e["op"] == "wrap_shift"})

        # A single Ctrl+Z puts the master and the pins back, byte for byte.
        self.ctrl_z()
        self.b.wait_for(f"{M}.S.layers.master.sha === {json.dumps(master_sha0)}")
        self.settle()
        master2, master_sha2 = self.studio.pixels("tile")
        pins2, pins_sha2 = self.studio.pixels("tile", "pins")
        self.assertEqual((master_sha2, pins_sha2), (master_sha0, pins_sha0))
        self.assertTrue(np.array_equal(master2, master0))
        self.assertTrue(np.array_equal(pins2, pins0))
        self.assertEqual(self.js(f"{M}.S.layers.pins.sha"), pins_sha0)
        self.assertEqual(self.js(f"Array.from({M}.S.layers.pins.data)"), pins0.reshape(-1).tolist())
        self.assertEqual(self.js(f"Array.from({M}.S.layers.master.data)"), master0.reshape(-1).tolist())
        self.assert_clean_page()

    def test_wrap_shift_moves_every_layer_in_one_undoable_step(self):
        self.make_asset("tile", _block_sprite(8, 1, 4))
        self.open("tile")
        self.click("#btn-layer-add")
        self.b.wait_for(f"({M}.S.stack || []).length === 2")
        self.settle()
        self.paint(6, 6)
        self.settle()
        before = {k: self.studio.pixels("tile", k) for k in ("master", "layer:base", "layer:layer-1")}

        self.js(f"{M}.wrapShift(3, 2)")
        self.settle()
        for kind, (arr, sha) in before.items():
            now, now_sha = self.studio.pixels("tile", kind)
            self.assertTrue(np.array_equal(now, np.roll(arr, (2, 3), axis=(0, 1))), kind)
            self.assertNotEqual(now_sha, sha, kind)
            self.assertEqual(self.js(f"{M}.S.layers[{json.dumps(kind)}].sha"), now_sha, kind)
        self.assertEqual(self.buffer_px("layer:layer-1", 1, 0)[3], 255, "the painted pixel wrapped around")

        self.ctrl_z()
        self.b.wait_for(f"{M}.S.layers.master.sha === {json.dumps(before['master'][1])}")
        self.settle()
        for kind, (arr, sha) in before.items():
            now, now_sha = self.studio.pixels("tile", kind)
            self.assertEqual(now_sha, sha, kind)
            self.assertTrue(np.array_equal(now, arr), kind)
        self.assertEqual(len(self.js(f"{M}.S.stack")), 2)
        self.assert_clean_page()

    # -- 3. quality lint ----------------------------------------------------------------

    def test_quality_checks_list_an_orphan_pixel(self):
        arr = _block_sprite()
        arr[13, 13] = ORPHAN   # a lone pixel with no same-color neighbour
        self.make_asset("blob", arr)
        self.open("blob")
        orphan = "#lint-list .lint-item[data-rule=\"orphan_pixels\"]"

        self.b.wait_for(f"!!{M}.S.lint")
        self.assertFalse(self.js("document.querySelector('#opt-quality').checked"))
        self.assertIsNone(self.js(f"document.querySelector({json.dumps(orphan)})"))
        self.assertIsNone(self.js(f"{M}.S.quality"))

        self.click("#opt-quality")
        self.b.wait_for(f"!!document.querySelector({json.dumps(orphan)})")
        self.assertEqual(self.js(f"document.querySelector({json.dumps(orphan)}).dataset.kind"), "quality")
        self.assertIn("orphan", self.js(f"document.querySelector({json.dumps(orphan)}).textContent"))
        issue = self.js(f"{M}.S.quality.issues.find((i) => i.rule === 'orphan_pixels')")
        self.assertEqual(issue["pixels"], [[13, 13]])
        self.assertEqual(issue["count"], 1)
        self.assertTrue(self.js("!!document.querySelector('#quality-head')"))

        # Click-to-focus: the issue's pixels become the one highlighted overlay on the canvas.
        self.click(orphan)
        self.assertEqual(self.js(f"{M}.S.focusIssue && {M}.S.focusIssue.pixels"), [[13, 13]])
        self.assertEqual(self.js(f"document.querySelector({json.dumps(orphan)}).getAttribute('aria-pressed')"), "true")
        self.assertTrue(self.js(f"{M}.S.lintOverlay"))

        # Switching the checks off takes the advisory issues back out of the list.
        self.click("#opt-quality")
        self.b.wait_for(f"!document.querySelector({json.dumps(orphan)})")
        self.assertIsNone(self.js(f"{M}.S.quality"))
        self.assertIsNone(self.js(f"{M}.S.focusIssue"))
        self.assert_clean_page()

    # -- flat-master operations on a layered asset --------------------------------------

    def test_outline_on_a_layered_asset_asks_to_flatten(self):
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.click("#btn-layer-add")
        self.b.wait_for(f"({M}.S.stack || []).length === 2")
        self.settle()
        _, sha = self.studio.pixels("hero")
        title = "document.querySelector('#confirm-title').textContent"
        is_open = "document.querySelector('#dlg-confirm').open"

        # Declining leaves the asset exactly as it was.
        self.click("#btn-outline")
        self.b.wait_for(is_open)
        self.assertEqual(self.js(title), "Flatten 2 layers? (undoable)")
        self.click("#confirm-cancel")
        self.b.wait_for(f"!{is_open}")
        self.settle()
        self.assertEqual(len(self.js(f"{M}.S.stack")), 2)
        self.assertEqual(self.studio.pixels("hero")[1], sha)

        # Confirming retries with on_layers=flatten: the outline lands and the stack is gone.
        self.click("#btn-outline")
        self.b.wait_for(is_open)
        self.click("#confirm-ok")
        self.b.wait_for(f"{M}.S.stack === null")
        self.settle()
        self.assertFalse(self.js(is_open))
        self.assertEqual(self.js(f"{M}.editKind()"), "master")
        self.assertEqual(self.rows(), [])
        master, new_sha = self.studio.pixels("hero")
        self.assertNotEqual(new_sha, sha)
        self.assertEqual(master[4, 6].tolist(), [0, 0, 0, 255], "a black outline pixel above the block")
        self.assertIsNone(self.studio.request("GET", "/api/assets/hero/layers")["layers"])
        self.assertEqual(self.js(f"{M}.S.layers.master.sha"), new_sha)

        # (undoable): one Ctrl+Z brings the layer stack back.
        self.ctrl_z()
        self.b.wait_for(f"({M}.S.stack || []).length === 2")
        self.settle()
        self.assertEqual(self.studio.pixels("hero")[1], sha)
        self.assertEqual(self.rows(), ["layer-1", "base"])
        self.assert_clean_page()

    # -- export: emission presets ------------------------------------------------------

    def test_export_sends_the_emissive_choice(self):
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.js("(() => { window.__exports = []; const real = window.fetch;"
                " window.fetch = (url, init) => { if (String(url).endsWith('/export')) window.__exports.push(JSON.parse(init.body));"
                " return real(url, init); }; })()")
        self.click('#insp-tabs [data-tab="export"]')
        custom = "document.querySelector('#ex-emissive-custom')"
        self.assertEqual(self.js("[...document.querySelector('#ex-emissive').options].map((o) => o.value)"),
                         ["auto", "neon", "flame", "none", "custom"])
        self.assertTrue(self.js(f"{custom}.hidden"))

        def choose(value: str) -> None:
            self.js(f"(() => {{ const s = document.querySelector('#ex-emissive'); s.value = {json.dumps(value)};"
                    " s.dispatchEvent(new Event('change', { bubbles: true })); })()")

        def export() -> dict:
            n = self.js("window.__exports.length")
            self.click("#btn-export")
            self.b.wait_for(f"window.__exports.length > {n} && !document.querySelector('#btn-export').disabled")
            return self.js("window.__exports[window.__exports.length - 1]")

        for box in ("gif", "godot"):
            self.click(f'#pane-export [data-format="{box}"]')
        self.click('#pane-export [data-format="emission"]')

        self.assertEqual(export()["emissive"], "auto")
        self.assertTrue(self.js("[...document.querySelectorAll('#export-files a')].length > 0"))
        choose("flame")
        self.assertTrue(self.js(f"{custom}.hidden"))
        sent = export()
        self.assertEqual(sent["emissive"], "flame")
        self.assertIn("emission", sent["formats"])

        choose("custom")
        self.assertFalse(self.js(f"{custom}.hidden"))
        self.js(f"{custom}.value = ' neon , #ffcc00 '")
        self.assertEqual(export()["emissive"], "neon,#ffcc00")
        self.assert_clean_page()


if __name__ == "__main__":
    unittest.main()
