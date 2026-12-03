"""Round-2 Studio front end (T6 shell + T7 editor), in headless Chromium against a live Studio server.

Quality plan round 2, section 4.8:
  ST-9  the candidate tray docks across the stage: every candidate fully visible at 3x or more with no
        scrolling at 1280x800 and 1366x657, warnings in plain words with an action, no CLI flag text, and
        streamed + final renders never duplicate a card (round 1's renderTray race).
  ST-10 the stage is at least 55% of the window at 1280x800 and 1366x657 with the starter hero open.
  ST-11 one click on Export shows where the files went (folder, files, Download zip).
  ST-12 asset rename / duplicate / delete (with restore), canvas resize, frame add / duplicate / delete /
        move / duration: each one undoable.
  ST-13 the gameplay-box editor round-trips to `export --formats godot_scene`; ellipse and move tools;
        brush 16; the History panel names every step and jumps to one.
  ST-14 light theme and interface size on the same tokens: the contrast sweep passes in both themes, and
        prompt, Generate and status fit at 1366x657.
  ST-15 the AI animation job: frames stream into the tray and Use these frames writes them.

Skipped without the studio extra or a Chromium binary (like ``test_studio_gui_v11``).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # shared Studio test harness
    from tests import test_studio as ts
    from tests import test_studio_gui_v11 as gui
except ImportError:  # pragma: no cover - run from inside tests/
    import test_studio as ts  # type: ignore[no-redef]
    import test_studio_gui_v11 as gui  # type: ignore[no-redef]
from browser_harness import CTRL, BrowserSession, find_browser, skip_without_browser  # noqa: E402

M = "window.__mode8"
SIZES = ((1280, 800), (1366, 657))


def _make_project(root: Path) -> None:
    """The platformer starter (its hero is the gate's 64x72 knight), scaffolded once per run and copied per
    test (``gui.starter_copy``: no test here checks the scaffold itself). When another track's code in flux
    breaks the scaffold, a plain project with the same knight archetype, rigged, stands in."""
    from mode8.project import init_project

    try:
        gui.starter_copy(root, "platformer")
        return
    except Exception:  # noqa: BLE001 - the Studio front end is what is under test here
        shutil.rmtree(root, ignore_errors=True)
    init_project(root, name="r2")
    from starlette.testclient import TestClient

    from mode8.studio import create_app

    c = TestClient(create_app(root, token=gui.TOKEN, enable_watcher=False))
    h = {"X-Mode8-Token": gui.TOKEN, "Host": "127.0.0.1"}
    c.post("/api/assets", headers=h, json={"name": "hero", "archetype": "knight_right", "palette": "nes_master_gothic"})
    c.post("/api/assets/hero/rig", headers=h, json={})


def _fake_job(asset: str, n: int, *, status: str = "completed", job_id: str = "fakejob", **extra) -> dict:
    """A finished gen job whose candidates are the asset's own master (an image the server really serves)."""
    cands = [{"index": i, "url": f"/api/assets/{asset}/image/master", "pass": i % 2 == 1, "pose_match": 0.9,
              "failed_rules": [] if i % 2 else ["sharpness"]} for i in range(1, n + 1)]
    return {"id": job_id, "job_id": job_id, "status": status, "asset": asset, "mode": "gen", "candidates": cands,
            "candidates_total": n, **extra}


@unittest.skipUnless(ts.HAVE_STUDIO and gui.HAVE_UVICORN, "the studio extra (starlette, uvicorn) is not installed")
@unittest.skipUnless(find_browser(), "no Chromium/Chrome binary found (set CHROMIUM_BIN)")
@skip_without_browser
class StudioRound2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "disabled:"}):
            cls.b = BrowserSession(viewport=(1280, 800))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.b.close()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.b.set_viewport(1280, 800)
        self.b.exceptions.clear()

    # -- helpers ---------------------------------------------------------------------------------
    def serve(self, comfy_url: str = "http://127.0.0.1:9") -> gui._Live:
        _make_project(self.root)
        live = gui._Live(self.root, comfy_url)
        self.addCleanup(live.close)
        self.live = live
        return live

    def open(self, asset: str = "hero") -> None:
        self.b.goto(self.live.url(asset))
        self.b.wait_for(f"!!{M}", timeout=15)
        self.b.evaluate(f"{M}.ready", timeout=30)
        self.settle()
        # A fresh browser profile per test is not guaranteed (an ephemeral port can repeat): reset the shell.
        self.b.evaluate("window.__mode8shell.setDisplay({theme: 'dark', scale: 1})")
        self.settle()

    def settle(self) -> None:
        self.b.evaluate(f"{M}.settle ? {M}.settle() : null", timeout=30)

    def js(self, expr: str):
        return self.b.evaluate(expr, timeout=30)

    def fire(self, expr: str) -> None:
        """Start an async UI action without waiting for it (it may open a dialog)."""
        self.js(f"(() => {{ {expr}; return 1; }})()")

    def detail(self, asset: str = "hero") -> dict:
        return self.live.request("GET", f"/api/assets/{asset}")

    def assert_tray_fits(self, n: int, vw: int, vh: int) -> None:
        plan = self.js(f"{M}.tray.plan")
        self.assertIsNotNone(plan, "the tray did not lay out")
        self.assertGreaterEqual(plan["zoom"], 3, f"candidates at {plan['zoom']}x at {vw}x{vh}")
        rects = self.js("[...document.querySelectorAll('#tray .cand canvas')].map((c) => { const r ="
                        " c.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom, r.width]; })")
        self.assertEqual(len(rects), n)
        w = self.js(f"{M}.tray.cardEl(1).querySelector('canvas').width")
        for left, top, right, bottom, width in rects:
            self.assertTrue(left >= 0 and top >= 0 and right <= vw and bottom <= vh,
                            f"candidate tile {left:.0f},{top:.0f}-{right:.0f},{bottom:.0f} is not fully visible at {vw}x{vh}")
            self.assertGreaterEqual(round(width), 64 * 3 - 1)
        self.assertGreaterEqual(w, 64 * 3)
        scroll = self.js("(() => { const b = document.querySelector('#tray-body'); return b.scrollWidth - b.clientWidth; })()")
        self.assertLessEqual(scroll, 1, "the tray scrolls sideways")

    # -- ST-10 -----------------------------------------------------------------------------------
    def test_st10_stage_share_with_the_starter_hero(self) -> None:
        self.serve()
        for vw, vh in SIZES:
            self.b.set_viewport(vw, vh)
            self.open("hero")
            time.sleep(0.3)
            x, y, w, h = self.b.rect("#stage")
            share = w * h / (vw * vh)
            self.assertGreaterEqual(share, 0.55, f"stage is {share:.1%} of {vw}x{vh}")
            # the art auto-fits at a whole zoom, and the timeline is a strip until Play or a frame is picked
            zoom = self.js(f"{M}.S.view.zoom")
            self.assertEqual(zoom, int(zoom))
            self.assertEqual(self.js("document.querySelector('#timeline').dataset.collapsed"), "true")
            self.assertEqual(self.js("document.querySelector('#stage-preview').dataset.collapsed"), "true")
        self.b.key("Enter")
        self.b.wait_for("document.querySelector('#timeline').dataset.collapsed === 'false'", timeout=5)
        self.b.key("Enter")

    # -- ST-9 ------------------------------------------------------------------------------------
    def test_st9_tray_tiles_fit_at_3x_and_never_duplicate(self) -> None:
        self.serve()
        for vw, vh in SIZES:
            self.b.set_viewport(vw, vh)
            self.open("hero")
            for n in (1, 2, 4):
                job = _fake_job("hero", n, job_id=f"fake{n}{vw}")
                running = {**job, "status": "running", "stage": "rendering", "candidate": n,
                           "candidates": job["candidates"][:-1]}
                # streamed update, final report and a repeat, back to back: the old race doubled cards
                self.js(f"(() => {{ const t = {M}.tray; t.render({json.dumps(running)}); t.render({json.dumps(job)});"
                        f" t.render({json.dumps(job)}); return 1; }})()")
                self.b.wait_for(f"document.querySelectorAll('#tray .cand').length === {n} &&"
                                f" [...document.querySelectorAll('#tray .cand')].every((c) => !c.classList.contains('pending'))",
                                timeout=10)
                self.assertEqual(self.js("document.querySelectorAll('#tray-dock .cand').length"), n)
                self.assertFalse(self.js("document.querySelector('#tray-dock').hidden"))
                self.assert_tray_fits(n, vw, vh)
            self.js(f"{M}.tray.reset()")

    def test_st9_real_job_fills_the_tray_and_speaks_plain_words(self) -> None:
        comfy = gui.ReadyComfy()
        self.addCleanup(comfy.close)
        self.serve(comfy.url)
        for vw, vh in SIZES:
            self.b.set_viewport(vw, vh)
            self.open("hero")
            self.b.click_element('#insp-tabs [data-tab="ai"]')
            self.b.click_element("#ai-prompt")
            self.js("document.querySelector('#ai-prompt').value = ''")
            self.b.type_text("armored knight with a blue cloak")
            self.js("document.querySelector('#opt-ai-n [data-n=\"2\"]').click()")
            comfy.hold.set()
            self.b.wait_for("!document.querySelector('#btn-generate').disabled", timeout=15)
            self.b.click_element("#btn-generate")
            # the tray opens at once with a placeholder per candidate, in view under the canvas
            self.b.wait_for("!document.querySelector('#tray-dock').hidden &&"
                            " document.querySelectorAll('#tray-pending .cand').length === 2", timeout=15)
            comfy.hold.clear()
            self.b.wait_for("document.querySelectorAll('#tray .cand').length === 2 &&"
                            " !document.querySelector('#btn-generate').disabled", timeout=60)
            self.settle()
            time.sleep(0.5)
            self.assert_tray_fits(2, vw, vh)
            shown = self.js("document.querySelector('#tray-dock').innerText + '\\n' + document.querySelector('#pane-ai').innerText")
            for marker in ("--", "mode8 ", "Errno", "Traceback"):
                self.assertNotIn(marker, shown)
            # compare: the wipe starts half and half and the context bar offers Hold and Done
            self.js(f"{M}.tray.cardEl(1).click()")
            self.assertEqual(self.js(f"{M}.S.wipe"), 50)
            self.assertTrue(self.js("!!document.querySelector('#ctx-wipe')"))
            self.b.key("Escape")
            self.assertFalse(self.js(f"!!{M}.S.peekPin"))

    def test_st9_warnings_become_plain_sentences_with_an_action(self) -> None:
        self.serve()
        self.open("hero")
        samples = [
            "the art is finer than 64x72 (about 272x305 art pixels, reduced 4.2:1); expect detail loss, or use "
            "a larger draft (mode8 draft --size)",
            "the palette cannot hold this art (palette_fit 0.081 > 0.06; worst served: #aa0000 -> #881111); try an "
            "auto palette (no --palette) or a palette with those colors",
            "--art-type tile is experimental: the model tends to paint a sheet of small tiles",
        ]
        out = self.js("(async () => { const m = await import(new URL('static/tray.js', location.href));"
                      f" return {json.dumps(samples)}.map((w) => m.plainWarning(w)); }})()")
        self.assertEqual([o["action"] for o in out], ["sharper", "colors", None])
        for o in out:
            self.assertNotIn("--", o["text"])
            self.assertNotIn("mode8 ", o["text"])
            self.assertTrue(o["text"][0].isupper() and o["text"].endswith("."), o["text"])
        self.assertIn("soft", out[0]["text"].lower())
        # the tray shows the advice with its button (server advice params retry the same job)
        job = _fake_job("hero", 2, warnings=[samples[0]],
                        advice=[{"code": "soft", "text": "Came out soft compared to the render.", "params": {"passes": 2}}])
        self.js(f"{M}.tray.render({json.dumps(job)})")
        self.b.wait_for("!document.querySelector('#tray-advice').hidden", timeout=5)
        advice = self.js("document.querySelector('#tray-advice').innerText")
        self.assertIn("Regenerate sharper", advice)
        self.assertEqual(advice.count("soft"), 1, advice)   # the warning and the advice say it once
        self.assertNotIn("--", advice)

    # -- ST-11 -----------------------------------------------------------------------------------
    def test_st11_export_shows_where_the_files_went(self) -> None:
        self.serve()
        for vw, vh in SIZES:
            self.b.set_viewport(vw, vh)
            self.open("hero")
            self.b.click_element('#insp-tabs [data-tab="export"]')
            self.b.click_element("#btn-export")
            self.b.wait_for("!document.querySelector('#export-result').hidden &&"
                            " document.querySelectorAll('#export-files a').length > 0", timeout=60)
            # the card and the Export button are both on screen, no scrolling needed
            for sel in ("#export-result", "#btn-export", "#export-out", "#btn-export-zip"):
                x, y, w, h = self.b.rect(sel)
                self.assertTrue(w > 0 and h > 0 and y >= 0 and y + h <= vh, f"{sel} not in view at {vw}x{vh}")
            text = self.js("document.querySelector('#export-result').innerText")
            self.assertIn("exports/hero", text)
            self.assertRegex(text, r"Exported \d+ files")
        # More options appear with the formats that read them
        self.js("document.querySelector('#pane-export [data-format=\"normal\"]').click()")
        self.assertFalse(self.js("document.querySelector('#ex-bevel-field').hidden"))
        self.js("document.querySelector('#pane-export [data-format=\"godot_scene\"]').click()")
        self.assertFalse(self.js("document.querySelector('#ex-scene-field').hidden"))

    def test_st11_zip_is_a_valid_archive(self) -> None:
        self.serve()
        self.open("hero")
        out = self.js("(async () => { const m = await import(new URL('static/api.js', location.href));"
                      " const enc = new TextEncoder(); const z = m.zipStore([{name: 'a.txt', bytes: enc.encode('hello')},"
                      " {name: 'b/c.json', bytes: enc.encode('{}')}]);"
                      " return [...new Uint8Array(await z.arrayBuffer())]; })()")
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(bytes(out))) as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(zf.read("a.txt"), b"hello")
            self.assertEqual(zf.read("b/c.json"), b"{}")

    # -- ST-12 -----------------------------------------------------------------------------------
    def test_st12_asset_rename_duplicate_delete_restore(self) -> None:
        self.serve()
        self.open("hero")
        # rename through the dialog, then Undo renames it back
        self.fire(f"{M}.renameAsset('hero')")
        self.b.wait_for("document.querySelector('#dlg-prompt').open", timeout=5)
        self.js("document.querySelector('#prompt-input').value = 'knight'")
        self.b.click_element("#prompt-ok")
        self.b.wait_for(f"{M}.S.name === 'knight'", timeout=15)
        self.assertTrue((self.root / "assets" / "knight").is_dir())
        self.js(f"{M}.serverUndo('undo')")
        self.b.wait_for(f"{M}.S.name === 'hero'", timeout=15)
        self.assertTrue((self.root / "assets" / "hero").is_dir())
        # duplicate, delete the copy, restore it from the notice
        self.fire(f"{M}.duplicateAsset('hero')")
        self.b.wait_for("document.querySelector('#dlg-prompt').open", timeout=5)
        self.b.click_element("#prompt-ok")
        self.b.wait_for(f"{M}.S.name === 'hero_copy'", timeout=15)
        self.fire(f"{M}.deleteAsset('hero_copy')")
        self.b.wait_for("document.querySelector('#dlg-confirm').open", timeout=5)
        self.b.click_element("#confirm-ok")
        self.b.wait_for(f"{M}.S.name !== 'hero_copy' && !{M}.S.assets.some((a) => a.name === 'hero_copy')", timeout=15)
        self.assertFalse((self.root / "assets" / "hero_copy").exists())
        undo = "[...document.querySelectorAll('#toasts .toast button')].find((b) => b.textContent === 'Undo')"
        self.b.wait_for(f"!!{undo}", timeout=10)
        self.js(f"{undo}.click()")
        self.b.wait_for(f"{M}.S.name === 'hero_copy'", timeout=15)
        self.assertTrue((self.root / "assets" / "hero_copy" / "master.png").is_file())

    def test_st12_canvas_resize_with_anchor_is_undoable(self) -> None:
        self.serve()
        self.open("hero")
        self.b.click_element("#asset-size")
        self.b.wait_for("document.querySelector('#dlg-resize').open", timeout=5)
        self.js("const w = document.querySelector('#resize-w'); w.value = '80'; w.dispatchEvent(new Event('input'));"
                "document.querySelector('#resize-anchor [data-anchor=\"s\"]').click(); 1")
        self.b.click_element("#resize-ok")
        self.b.wait_for(f"{M}.S.detail.size[0] === 80", timeout=15)
        self.assertEqual(self.detail()["size"], [80, 72])
        self.assertEqual(self.js("document.querySelector('#asset-size').textContent"), "80×72")
        self.js(f"{M}.serverUndo('undo')")
        self.b.wait_for(f"{M}.S.detail.size[0] === 64", timeout=15)
        self.assertEqual(self.detail()["size"], [64, 72])

    def test_st12_frames_add_duplicate_move_duration_delete(self) -> None:
        self.serve()
        self.open("hero")
        self.js(f"(() => {{ {M}.S.anim = 'walk'; return 1; }})()")
        self.js("document.querySelector('#tl-anim').value = 'walk'; document.querySelector('#tl-anim').dispatchEvent(new Event('change')); 1")
        self.b.click_element("#timeline-toggle")
        walk = lambda: self.detail()["animations"]["walk"]  # noqa: E731
        start = list(walk()["frames"])
        # duplicate the second frame from its menu
        self.js("document.querySelector('#filmstrip .frame[data-index=\"1\"]').dispatchEvent("
                "new MouseEvent('contextmenu', {bubbles: true, clientX: 300, clientY: 600}))")
        self.b.wait_for("!!document.querySelector('#ctx-menu')", timeout=5)
        self.js("[...document.querySelectorAll('#ctx-menu .menu-item')].find((e) => e.textContent === 'Duplicate').click()")
        self.b.wait_for(f"{M}.S.detail.animations.walk.frames.length === {len(start) + 1}", timeout=15)
        after_dup = walk()["frames"]
        self.assertEqual(len(after_dup), len(start) + 1)
        self.assertEqual(self.js("document.querySelectorAll('#filmstrip .frame').length"), len(start) + 1)
        # move it to the front, set a duration, add a frame, delete one
        self.js(f"{M}.timeline.actions.move({{index: 2, name: {json.dumps(after_dup[2])}}}, 0)")
        self.b.wait_for(f"{M}.S.detail.animations.walk.frames[0] === {json.dumps(after_dup[2])}", timeout=15)
        self.js(f"{M}.timeline.actions.duration({{index: 0, name: {json.dumps(after_dup[2])}}}, 3)")
        self.b.wait_for(f"{M}.S.detail.animations.walk.durations[0] === 3", timeout=15)
        self.assertIn("3×", self.js("document.querySelector('#filmstrip .frame[data-index=\"0\"]').innerText"))
        self.js(f"{M}.timeline.actions.add('blank')")
        self.b.wait_for(f"{M}.S.detail.animations.walk.frames.length === {len(start) + 2}", timeout=15)
        last = walk()["frames"][-1]
        self.js(f"{M}.timeline.actions.remove({{index: {len(start) + 1}, name: {json.dumps(last)}}})")
        self.b.wait_for(f"{M}.S.detail.animations.walk.frames.length === {len(start) + 1}", timeout=15)
        # every step undoes: five undos (delete, add, duration, move, duplicate) bring the animation back
        for _ in range(5):
            self.js(f"{M}.serverUndo('undo')")
            self.settle()
        self.assertEqual(walk()["frames"], start)
        self.assertEqual(self.js(f"{M}.S.detail.animations.walk.frames"), start)

    # -- ST-13 -----------------------------------------------------------------------------------
    def test_st13_boxes_round_trip_to_the_godot_scene(self) -> None:
        self.serve()
        self.open("hero")
        names = self.detail()["animations"]
        frames = [f for a, v in names.items() if a.startswith("attack") for f in v["frames"]]
        attack = "attack" if "attack" in frames else (frames[0] if frames else None)
        self.assertIsNotNone(attack, "the knight has an attack animation")
        self.b.key("6")
        self.b.wait_for(f"{M}.S.mode === 'boxes' && !!{M}.boxes.data", timeout=15)
        self.js(f"{M}.setMode('boxes')")
        self.js(f"{M}.selectFrame({json.dumps(attack)})")
        self.b.wait_for(f"{M}.S.frame === {json.dumps(attack)} && {M}.S.mode === 'boxes'", timeout=10)
        self.js("document.querySelector('.box-kinds [data-box=\"hitbox\"]').click()")
        (x0, y0), (x1, y1) = self.js(f"[{M}.pixelToClient(40, 20), {M}.pixelToClient(52, 36)]")
        self.b.drag([(x0, y0), (x1, y1)], steps=6, modifiers=8)   # Shift: always a new box
        self.b.wait_for(f"(() => {{ const f = {M}.boxes.data.frames[{json.dumps(attack)}];"
                        " return f && f.hitbox && f.hitbox.w === 13 && f.hitbox.h === 17; })()", timeout=15)
        doc = json.loads((self.root / "assets" / "hero" / "boxes.json").read_text())
        self.assertEqual(doc["frames"][attack]["hitbox"], {"x": 40, "y": 20, "w": 13, "h": 17})
        # the export writes the edited hitbox into the scene
        exp = self.live.request("POST", "/api/assets/hero/export", {"formats": ["godot_scene"]})
        tscn = (self.root / exp["out_dir"] / "hero.tscn").read_text()
        self.assertIn("Vector2(13, 17)", tscn)
        # one undo puts the automatic box back
        self.js(f"{M}.serverUndo('undo')")
        self.b.wait_for(f"{M}.boxes.data.frames[{json.dumps(attack)}].auto.hitbox === true", timeout=15)

    def test_st13_ellipse_move_and_brush_16(self) -> None:
        self.serve()
        self.live.request("POST", "/api/assets", {"name": "blank", "size": [32, 32]})
        self.open("blank")
        self.b.key("c")
        self.assertEqual(self.js(f"{M}.S.tool"), "ellipse")
        (x0, y0), (x1, y1) = self.js(f"[{M}.pixelToClient(2, 2), {M}.pixelToClient(10, 10)]")
        self.b.drag([(x0, y0), (x1, y1)], steps=6)
        self.settle()
        on = lambda x, y: self.js(f"{M}.S.layers.master.data[({y} * 32 + {x}) * 4 + 3] > 0")  # noqa: E731
        self.assertTrue(on(6, 2) and on(2, 6) and on(10, 6) and on(6, 10), "ellipse outline")
        self.assertFalse(on(6, 6), "an outline ellipse is hollow")
        self.assertFalse(on(2, 2), "corners stay empty")
        # Move: arrows shift the layer one pixel, one undo step each
        self.b.key("w")
        self.b.click_element("#canvas")
        self.b.key("ArrowRight")
        self.settle()
        self.assertTrue(on(7, 2) and on(11, 6))
        self.assertFalse(on(2, 6))
        # brush 16 paints a 16x16 square
        self.b.key("b")
        for _ in range(8):
            self.b.key("]")
        self.assertEqual(self.js(f"{M}.S.size"), 16)
        cx, cy = self.js(f"{M}.pixelToClient(20, 20)")
        self.b.click(cx, cy)
        self.settle()
        # a 16 px brush centred on (20, 20) covers 13..28 on both axes (the ellipse stays left of x 12)
        painted = self.js(f"(() => {{ let n = 0; const d = {M}.S.layers.master.data;"
                          " for (let y = 0; y < 32; y++) for (let x = 12; x < 32; x++) n += d[(y * 32 + x) * 4 + 3] > 0; return n; })()")
        self.assertEqual(painted, 256)

    def test_st13_history_names_steps_and_jumps(self) -> None:
        self.serve()
        self.live.request("POST", "/api/assets", {"name": "blank", "size": [16, 16]})
        self.open("blank")
        for i in range(3):
            cx, cy = self.js(f"{M}.pixelToClient({2 + i}, 2)")
            self.b.click(cx, cy)
            self.settle()
        self.b.click_element('#insp-tabs [data-tab="history"]')
        self.b.wait_for("document.querySelectorAll('#history-list .hist-row').length >= 4", timeout=10)
        rows = self.js("[...document.querySelectorAll('#history-list .hist-row')].map((r) => [r.dataset.state, r.innerText])")
        self.assertEqual(rows[0][0], "current")
        self.assertIn("Painted the artwork", rows[0][1])
        self.assertIn("Created", rows[-1][1])
        # click the oldest paint: two undos in one click
        self.js("document.querySelectorAll('#history-list .hist-row')[2].click()")
        self.b.wait_for("document.querySelectorAll('#history-list .hist-row')[2].dataset.state === 'current'", timeout=15)
        self.assertEqual(self.js("[...document.querySelectorAll('#history-list .hist-row')].filter((r) => r.dataset.state === 'undone').length"), 2)
        # and back up to the newest: two redos
        self.js("document.querySelectorAll('#history-list .hist-row')[0].click()")
        self.b.wait_for("document.querySelectorAll('#history-list .hist-row')[0].dataset.state === 'current'", timeout=15)

    # -- ST-14 -----------------------------------------------------------------------------------
    def test_st14_light_theme_scale_and_generate_fit(self) -> None:
        self.serve()
        self.b.set_viewport(1366, 657)
        self.open("hero")
        self.b.click_element('#insp-tabs [data-tab="ai"]')
        for theme in ("dark", "light"):
            self.js(f"window.__mode8shell.setDisplay({{theme: '{theme}', scale: 1}})")
            time.sleep(0.2)
            self.assertEqual(self.js("document.documentElement.dataset.theme"), theme)
            audit = self.b.style_audit("#app")
            self.assertEqual(audit["low_contrast"], [], f"text under 4.5:1 in the {theme} theme")
            self.assertLessEqual(len({(p[0], p[1]) for p in audit["pairs"]}), 4)
            fit = self.js("(() => { const p = document.querySelector('#ai-prompt').getBoundingClientRect();"
                          " const s = document.querySelector('#ai-scroll').getBoundingClientRect();"
                          " const g = document.querySelector('#btn-generate').getBoundingClientRect();"
                          " return [p.top >= s.top - 1 && p.bottom <= s.bottom + 1, g.bottom <= innerHeight && g.height > 0]; })()")
            self.assertEqual(fit, [True, True], f"prompt / Generate not both visible at 1366x657 ({theme})")
        # the canvas color follows the theme; the interface size scales the chrome, never the canvas pixels
        bg = self.js("getComputedStyle(document.documentElement).getPropertyValue('--canvas-bg').trim()")
        self.assertNotEqual(bg, "#0a0c14")
        for scale in (0.9, 1.15, 1.5):
            self.js(f"window.__mode8shell.setDisplay({{scale: {scale}}})")
            time.sleep(0.2)
            self.assertAlmostEqual(float(self.js("getComputedStyle(document.querySelector('#topbar')).zoom")), scale, places=2)
            self.assertEqual(self.js("getComputedStyle(document.querySelector('#stage')).zoom"), "1")
            self.assertLessEqual(self.js("document.documentElement.scrollWidth"), 1366)
            zoom = self.js(f"{M}.S.view.zoom")
            self.assertEqual(zoom, int(zoom))
        self.js("window.__mode8shell.setDisplay({theme: 'dark', scale: 1})")

    # -- ST-15 -----------------------------------------------------------------------------------
    def test_st15_animate_job_streams_frames_into_the_tray(self) -> None:
        self.serve()
        self.open("hero")
        routes = self.js(f"{M}.S.info.routes || null")
        want_button = bool(routes and routes.get("jobs_animate"))
        self.assertEqual(self.js("!document.querySelector('#anim-ai').hidden"), want_button)
        frames = [{"index": i, "name": f"walk_{i - 1}", "url": "/api/assets/hero/image/master",
                   "duration_ms": 100, "status": "done" if i <= 2 else "pending"} for i in range(1, 7)]
        job = {"id": "anim1", "status": "running", "kind": "animate", "asset": "hero", "animation": "walk",
               "frames_total": 6, "frame": 3, "stage": "rendering", "stage_label": "Repainting frame 3 of 6",
               "frames": frames}
        self.js(f"{M}.tray.render({json.dumps(job)})")
        self.b.wait_for("document.querySelectorAll('#tray .cand').length === 2 &&"
                        " document.querySelectorAll('#tray-pending .cand').length === 4", timeout=10)
        self.assertEqual(self.js("document.querySelector('#tray-title').textContent"), "AI walk")
        self.assertIn("frame 3 of 6", self.js("document.querySelector('#tray-status').textContent"))
        self.assertTrue(self.js("document.querySelector('#btn-tray-use').disabled"))
        done = {**job, "status": "completed", "frames": [{**f, "status": "done"} for f in frames]}
        self.js(f"{M}.tray.render({json.dumps(done)})")
        self.b.wait_for("document.querySelectorAll('#tray .cand').length === 6", timeout=10)
        self.assertFalse(self.js("document.querySelector('#btn-tray-use').disabled"))
        self.assertTrue(self.js("!!document.querySelector('#tray-refs [data-ref=\"play\"]')"))


def tearDownModule() -> None:  # noqa: N802 - unittest hook: drop the cached starter scaffold
    gui.tearDownModule()


if __name__ == "__main__":
    unittest.main()
