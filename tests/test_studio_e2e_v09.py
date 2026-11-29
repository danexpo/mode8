"""End-to-end tests of the v0.9 Studio front end (engine exports, UI kit) in a real headless Chromium.

Same rig as ``tests/test_studio_e2e.py``: a live Studio server on an ephemeral loopback port with a
temporary project, opened at ``/?token=...&selftest=1`` so ``window.__mode8`` exposes editor state.
Every user action goes through the real DOM (checkbox and button clicks, form submit) and every
result is checked against the server and the files it wrote.

Skipped cleanly when Chromium, ``websockets`` or the ``studio`` extra is not installed.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_harness import BrowserSession, find_browser, skip_without_browser  # noqa: E402

try:  # the optional studio extra
    from test_studio_e2e import HAVE_STUDIO, TOKEN, LiveStudio, _block_sprite

    if HAVE_STUDIO:
        from mode8.project import Mode8Project, init_project
        from mode8.ui import UI_KINDS, UI_STYLES, generate_ui_image
except Exception:  # pragma: no cover - exercised only without the studio extra
    HAVE_STUDIO = False

M = "window.__mode8"
WEB = ["pixi", "phaser", "css"]
OTHER = ["love2d", "indexed", "unity"]

# Hooks the page's blob downloads: every <a download> click on a blob: URL is recorded as
# {name, type, text} instead of being handed to the browser's download manager.
DOWNLOAD_HOOK = """(() => {
  window.__downloads = [];
  const blobs = new Map();
  const make = URL.createObjectURL.bind(URL);
  URL.createObjectURL = (blob) => { const u = make(blob); blobs.set(u, blob); return u; };
  const realClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    const blob = blobs.get(this.href);
    if (!blob || !this.hasAttribute('download')) return realClick.call(this);
    blob.text().then((text) => window.__downloads.push({ name: this.getAttribute('download'), type: blob.type, text }));
  };
})()"""

# Records the JSON body of every POST to one endpoint suffix in window.__posts.
POST_HOOK = """(() => {
  window.__posts = [];
  const real = window.fetch;
  window.fetch = (url, init) => {
    if (init && init.method === 'POST' && String(url).endsWith(%s)) window.__posts.push(JSON.parse(init.body));
    return real(url, init);
  };
})()"""


@unittest.skipUnless(HAVE_STUDIO, "the studio extra (starlette, uvicorn) is not installed")
@unittest.skipUnless(find_browser(), "no Chromium/Chrome binary found (set CHROMIUM_BIN)")
@skip_without_browser
class StudioV09EndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="e2e")
        self.project = Mode8Project(self.root)
        self.studio = LiveStudio(self.root)
        self.addCleanup(self.studio.close)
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
        self.b.evaluate(f"{M}.settle()", timeout=30)

    def js(self, expr: str):
        return self.b.evaluate(expr)

    def click(self, selector: str) -> None:
        self.b.wait_for(f"(() => {{ const el = document.querySelector({json.dumps(selector)});"
                        " if (!el || el.disabled) return false; el.click(); return true; })()", timeout=10)

    def visible(self, selector: str) -> bool:
        """True when the element exists and neither it nor an ancestor is `hidden`."""
        return self.js(f"(() => {{ const el = document.querySelector({json.dumps(selector)});"
                       " return !!el && !el.closest('[hidden]') && el.getClientRects().length > 0; })()")

    def set_formats(self, *formats: str) -> None:
        """Tick exactly `formats` in the Export pane, each through a real click on its checkbox."""
        for fmt in self.js("[...document.querySelectorAll('#pane-export [data-format]')].map((c) => c.dataset.format)"):
            want = fmt in formats
            if self.js(f"document.querySelector('#pane-export [data-format=\"{fmt}\"]').checked") != want:
                self.click(f'#pane-export [data-format="{fmt}"]')

    def export(self) -> dict:
        n = self.js("window.__posts.length")
        self.click("#btn-export")
        self.b.wait_for(f"window.__posts.length > {n} && !document.querySelector('#btn-export').disabled"
                        " && document.querySelectorAll('#export-files a').length > 0", timeout=30)
        return self.js("window.__posts[window.__posts.length - 1]")

    def links(self) -> list[str]:
        return self.js("[...document.querySelectorAll('#export-files a')].map((a) => a.getAttribute('download'))")

    def download(self, filename: str) -> dict:
        n = self.js("window.__downloads.length")
        self.click(f'#export-files a[download="{filename}"]')
        self.b.wait_for(f"window.__downloads.length > {n}", timeout=10)
        return self.js("window.__downloads[window.__downloads.length - 1]")

    def fetch_export(self, asset: str, filename: str) -> tuple[bytes, dict]:
        req = urllib.request.Request(f"{self.studio.base}/api/exports/{asset}/{filename}",
                                     headers={"X-Mode8-Token": TOKEN})
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.read(), {k.lower(): v for k, v in res.headers.items()}

    def assert_clean_page(self) -> None:
        self.js("1")
        thrown = [ev for ev in self.b._events if ev.get("method") == "Runtime.exceptionThrown"]
        self.assertEqual(thrown, [], "uncaught exception in the page")
        self.assertEqual([c for c in self.b.console if c.get("type") == "error"], [], "console.error in the page")
        self.assertEqual(self.js("[...document.querySelectorAll('.toast.error')].map((t) => t.textContent)"), [])

    # -- export pane -------------------------------------------------------------------

    def test_format_groups_render_with_unity_tagged_experimental(self):
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.click('#insp-tabs [data-tab="export"]')

        groups = self.js("[...document.querySelectorAll('#pane-export fieldset.fmt-group')]"
                         ".filter((g) => !g.hidden).map((g) => g.querySelector('legend').textContent.trim())")
        self.assertEqual(groups, ["Godot", "Web", "Other"])
        in_group = "[...document.querySelectorAll('#ex-group-%s [data-format]')].map((c) => c.dataset.format)"
        self.assertEqual(self.js(in_group % "web"), WEB)
        self.assertEqual(self.js(in_group % "other"), OTHER)
        self.assertIn("godot", self.js(in_group % "godot"))
        for fmt in WEB + OTHER:
            self.assertTrue(self.visible(f'#pane-export [data-format="{fmt}"]'), fmt)
            self.assertFalse(self.js(f"document.querySelector('#pane-export [data-format=\"{fmt}\"]').checked"),
                             f"{fmt} is opt-in")
        tagged = self.js("[...document.querySelectorAll('#pane-export .exp-tag')]"
                         ".map((t) => [t.closest('label').querySelector('[data-format]').dataset.format, t.textContent])")
        self.assertEqual(tagged, [["unity", "experimental"]])
        # The tag is part of the checkbox's label, so assistive tech announces it too.
        self.assertIn("experimental", self.js(
            "document.querySelector('#pane-export [data-format=\"unity\"]').closest('label').textContent"))

        # Engine options show only for the formats that read them.
        self.assertFalse(self.visible("#ex-engine-opts"))
        self.click('#pane-export [data-format="indexed"]')
        self.assertTrue(self.visible("#ex-palette"))
        self.assertFalse(self.visible("#ex-ppu"))
        self.assertEqual(self.js("document.querySelector('#ex-palette').options[0].value"), "")
        self.assertIn("vibrant_16", self.js("[...document.querySelector('#ex-palette').options].map((o) => o.value)"))
        self.click('#pane-export [data-format="unity"]')
        self.assertTrue(self.visible("#ex-ppu"))
        self.assertTrue(self.js("document.querySelector('#ex-ppu-field').textContent.trim().startsWith('Pixels per unit')"))
        self.click('#pane-export [data-format="indexed"]')
        self.assertFalse(self.visible("#ex-palette"))
        self.click('#pane-export [data-format="unity"]')
        self.assertFalse(self.visible("#ex-engine-opts"))

        # A server whose /api/info predates engine formats / UI kits: the new sections stay hidden.
        self.js(f"(() => {{ const i = {M}.S.info; delete i.engine_formats; delete i.ui_kinds; delete i.ui_styles;"
                f" {M}.renderEngineFormats(); {M}.renderUiKitOptions(); }})()")
        self.assertTrue(self.js("document.querySelector('#ex-group-web').hidden"))
        self.assertTrue(self.js("document.querySelector('#ex-group-other').hidden"))
        self.assertFalse(self.js("document.querySelector('#ex-group-godot').hidden"))
        self.assertTrue(self.js("document.querySelector('#new-ui-toggle').hidden"))
        self.assert_clean_page()

    def test_export_pixi_and_css_and_download_the_files(self):
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.js(POST_HOOK % json.dumps("/export"))
        self.js(DOWNLOAD_HOOK)
        self.click('#insp-tabs [data-tab="export"]')
        self.set_formats("pixi", "css")

        sent = self.export()
        self.assertEqual(sorted(sent["formats"]), ["css", "pixi"])
        self.assertNotIn("pixels_per_unit", sent)
        self.assertNotIn("palette", sent)
        links = self.links()
        for name in ("hero_pixi.json", "hero.css", "hero_demo.html"):
            self.assertIn(name, links)
        self.assertIn("hero_atlas.png", links, "the engines share the atlas image")

        pixi = self.download("hero_pixi.json")
        self.assertEqual(pixi["name"], "hero_pixi.json")
        self.assertIn("json", pixi["type"])
        data = json.loads(pixi["text"])
        self.assertIn("frames", data)
        self.assertIn("meta", data)
        on_disk = (self.root / "exports" / "hero" / "hero_pixi.json").read_text(encoding="utf-8")
        self.assertEqual(pixi["text"], on_disk)

        css = self.download("hero.css")
        self.assertTrue(css["type"].startswith("text/plain"), css["type"])
        self.assertIn(".m8-hero", css["text"])
        self.assertEqual(css["text"], (self.root / "exports" / "hero" / "hero.css").read_text(encoding="utf-8"))

        demo = self.download("hero_demo.html")
        self.assertTrue(demo["type"].startswith("text/plain"), "the demo page is never served as HTML")
        self.assertIn("hero.css", demo["text"])

        # The server side of those downloads: text/plain attachments, never sniffed or rendered.
        for name in ("hero.css", "hero_demo.html"):
            body, headers = self.fetch_export("hero", name)
            self.assertTrue(headers["content-type"].startswith("text/plain"), name)
            self.assertEqual(headers.get("x-content-type-options"), "nosniff", name)
            self.assertIn("attachment", headers.get("content-disposition", ""), name)
            self.assertIn(name, headers.get("content-disposition", ""))
        body, headers = self.fetch_export("hero", "hero_pixi.json")
        self.assertIn("application/json", headers["content-type"])
        self.assertEqual(json.loads(body), data)
        # No page navigation happened: the Studio is still on the same asset.
        self.assertEqual(self.js(f"{M}.S.name"), "hero")
        self.assert_clean_page()

    def test_engine_options_are_posted_for_indexed_and_unity(self):
        # The indexed export maps every pixel onto the chosen palette, so paint with one of its colors.
        vibrant = next(p for p in self.studio.request("GET", "/api/palettes")["palettes"] if p["name"] == "vibrant_16")
        ink = next(c for c in vibrant["colors"] if tuple(c[:3]) != (0, 0, 0))
        arr = _block_sprite()
        arr[arr[..., 3] > 0] = [*ink[:3], 255]
        self.make_asset("hero", arr)
        self.open("hero")
        self.js(POST_HOOK % json.dumps("/export"))
        self.click('#insp-tabs [data-tab="export"]')
        self.set_formats("indexed", "unity", "love2d")
        self.js("(() => { const s = document.querySelector('#ex-palette'); s.value = 'vibrant_16';"
                " s.dispatchEvent(new Event('change', { bubbles: true }));"
                " document.querySelector('#ex-ppu').value = '32'; })()")
        sent = self.export()
        self.assertEqual(sent["palette"], "vibrant_16")
        self.assertEqual(sent["pixels_per_unit"], 32)
        links = self.links()
        for name in ("hero_indexed.png", "hero.hex", "hero_atlas.png.meta", "hero.lua"):
            self.assertIn(name, links)
        meta = (self.root / "exports" / "hero" / "hero_atlas.png.meta").read_text(encoding="utf-8")
        self.assertIn("spritePixelsToUnits: 32", meta)

        # An out-of-range PPU is caught before any request is sent.
        n = self.js("window.__posts.length")
        self.js("document.querySelector('#ex-ppu').value = '0'")
        self.click("#btn-export")
        self.b.wait_for("!document.querySelector('#btn-export').disabled")
        self.assertEqual(self.js("window.__posts.length"), n)
        self.assertEqual(self.js("document.activeElement.id"), "ex-ppu")
        self.assert_clean_page()

    # -- new asset dialog ------------------------------------------------------------

    def test_create_ui_kit_asset_via_the_dialog(self):
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.js(POST_HOOK % json.dumps("/api/assets"))
        self.click("#btn-new")
        self.b.wait_for("document.querySelector('#dlg-new').open")

        toggle = "#new-ui-toggle"
        self.assertTrue(self.visible(toggle))
        self.assertEqual(self.js(f"document.querySelector('{toggle}').getAttribute('aria-pressed')"), "false")
        self.assertFalse(self.visible("#new-ui-fields"))
        # Keyboard: focus the UI Kit option and press Enter.
        self.js(f"document.querySelector('{toggle}').focus()")
        enter = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}
        self.b.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **enter})
        self.b.send("Input.dispatchKeyEvent", {"type": "char", "text": "\r", **enter})
        self.b.send("Input.dispatchKeyEvent", {"type": "keyUp", **enter})
        self.b.wait_for(f"document.querySelector('{toggle}').getAttribute('aria-pressed') === 'true'")
        self.assertTrue(self.js("document.querySelector('#dlg-new').open"), "Enter on the toggle does not submit")
        self.assertTrue(self.visible("#new-ui-kind"))
        self.assertTrue(self.visible("#new-ui-style"))
        self.assertFalse(self.visible("#new-w"), "a UI piece takes its kind's default size")
        self.assertFalse(self.visible("#new-archetype"))
        self.assertTrue(self.visible("#new-palette"))
        self.assertEqual(self.js("[...document.querySelector('#new-ui-kind').options].map((o) => o.value)"),
                         list(UI_KINDS))
        self.assertEqual(self.js("[...document.querySelector('#new-ui-style').options].map((o) => o.value)"),
                         list(UI_STYLES))
        self.assertEqual(self.js("document.querySelector('#new-ui-style').value"), "bevel")
        for sel in ("#new-ui-kind", "#new-ui-style"):
            self.assertTrue(self.js(f"!!document.querySelector('{sel}').closest('label')"), f"{sel} has a label")

        self.js("(() => { document.querySelector('#new-name').value = 'ui_button';"
                " document.querySelector('#new-ui-kind').value = 'button';"
                " document.querySelector('#new-ui-style').value = 'scifi'; })()")
        self.click("#new-create")
        self.b.wait_for(f"{M}.S.name === 'ui_button'", timeout=20)
        self.b.evaluate(f"{M}.settle()", timeout=30)
        self.assertFalse(self.js("document.querySelector('#dlg-new').open"))
        # No size or archetype: the piece takes its kind's default size. The palette field was
        # pre-filled with the open asset's palette, as for any new asset.
        palette = self.project.get_asset("hero")["palette"]
        self.assertEqual(self.js("window.__posts[window.__posts.length - 1]"),
                         {"name": "ui_button", "ui_kind": "button", "style": "scifi", "palette": palette})
        self.assertEqual(self.project.get_asset("ui_button")["palette"], palette)

        # The master on disk is exactly the UI-kit generator's piece in that palette.
        pal = self.studio.app.state.studio.palette_path(palette)
        want, _meta = generate_ui_image("button", palette_path=pal, style="scifi")
        master, _sha = self.studio.pixels("ui_button")
        self.assertEqual(master.shape[:2], (want.height, want.width))
        self.assertTrue(np.array_equal(master, np.asarray(want.convert("RGBA"))))

        # Picking a canvas starter leaves UI-kit mode again.
        self.click("#btn-new")
        self.b.wait_for("document.querySelector('#dlg-new').open")
        self.assertEqual(self.js(f"document.querySelector('{toggle}').getAttribute('aria-pressed')"), "true")
        self.click('#new-starters [data-starter="icon"]')
        self.assertEqual(self.js(f"document.querySelector('{toggle}').getAttribute('aria-pressed')"), "false")
        self.assertTrue(self.visible("#new-w"))
        self.assertFalse(self.visible("#new-ui-fields"))
        self.click("#new-cancel")
        self.assert_clean_page()

    def test_ui_kit_create_skips_invalid_hidden_canvas_size(self):
        # Regression: an out-of-range #new-w hidden by UI-kit mode silently blocked the form submit.
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.click("#btn-new")
        self.b.wait_for("document.querySelector('#dlg-new').open")
        self.js("document.querySelector('#new-w').value = '1000'")
        self.click("#new-ui-toggle")
        self.assertFalse(self.visible("#new-w"))
        self.assertTrue(self.js("document.querySelector('#new-w').disabled && document.querySelector('#new-h').disabled"))
        self.js("(() => { document.querySelector('#new-name').value = 'uix';"
                " document.querySelector('#new-ui-kind').value = 'panel'; })()")
        self.assertTrue(self.js("document.querySelector('#form-new').checkValidity()"))
        self.click("#new-create")
        self.b.wait_for(f"{M}.S.name === 'uix'", timeout=20)
        self.b.evaluate(f"{M}.settle()", timeout=30)
        self.assertFalse(self.js("document.querySelector('#dlg-new').open"))
        self.assertEqual(self.project.get_asset("uix")["name"], "uix")
        # Leaving UI-kit mode re-enables (and so re-validates) the canvas size inputs.
        self.click("#btn-new")
        self.b.wait_for("document.querySelector('#dlg-new').open")
        self.click("#new-ui-toggle")
        self.assertTrue(self.visible("#new-w"))
        self.assertFalse(self.js("document.querySelector('#new-w').disabled || document.querySelector('#new-h').disabled"))
        self.assertFalse(self.js("document.querySelector('#form-new').checkValidity()"), "1000 is out of range again")
        self.click("#new-cancel")
        self.assert_clean_page()

    def test_restored_engine_checkboxes_show_their_options_when_the_pane_opens(self):
        # Regression: a browser-restored tick (no `change` event) left the engine option fields hidden.
        self.make_asset("hero", _block_sprite())
        self.open("hero")
        self.assertFalse(self.visible("#pane-export"))
        self.js("for (const f of ['indexed', 'unity'])"
                " document.querySelector(`#pane-export [data-format=\"${f}\"]`).checked = true")
        self.click('#insp-tabs [data-tab="export"]')
        self.assertTrue(self.visible("#ex-palette-field"))
        self.assertTrue(self.visible("#ex-ppu-field"))
        # ... and a restore while the pane is already open is caught by `pageshow`.
        self.js("document.querySelector('#pane-export [data-format=\"unity\"]').checked = false;"
                " window.dispatchEvent(new Event('pageshow'))")
        self.assertFalse(self.visible("#ex-ppu-field"))
        self.assertTrue(self.visible("#ex-palette-field"))
        self.assert_clean_page()


if __name__ == "__main__":
    unittest.main()
