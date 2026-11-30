"""Review sheets for the product surfaces (plan section 8, items 6 to 8; gate 1 tools folded in by T1-9).

* ``godot``: each starter template (``mode8 init --template``) captured in Godot at frames 20/50/80 and at 4x
  (needs a ``godot`` binary; ``mode8.godot_project.capture``).
* ``studio``: the Studio on a fresh starter project at 1280x800 and 1366x657: landing, AI tab, export tab.
* ``site``: the site at 1440 and 390 px, dark and light, cut into screens; the UI-style switcher strip; five
  manual pages; the README rendered GitHub-style at a 980 px column.
* ``cli``: a transcript of the first-run commands on a pseudo-terminal (human output).

Every capture runs isolated: a missing browser or Godot writes a note image naming what is missing and the run
continues. ``python tests/quality/surfaces.py OUT [godot,studio,site,cli]``.
"""
from __future__ import annotations

import base64
import html
import http.server
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

CLI = [sys.executable, "-c", "import sys; from mode8.cli import main; sys.exit(main())"]
TEMPLATES = ("platformer", "topdown", "isometric", "scifi")
MANUAL_PAGES = ("index.html", "start/first-project.html", "make/generating-sprites.html", "make/animation.html",
                "make/tiles-and-autotiles.html")


def note(path: Path, text: str) -> str:
    """A placeholder sheet that says what could not be captured (never silently missing)."""
    im = Image.new("RGB", (900, 120), (60, 40, 40))
    d = ImageDraw.Draw(im)
    for i, line in enumerate(text.splitlines()[:6]):
        d.text((12, 10 + 16 * i), line[:140], fill=(255, 220, 210))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return str(path)


class _Server:
    """A static file server for a folder (site, manual, rendered README)."""

    def __init__(self, directory: Path, extra: dict[str, Path] | None = None):
        extra = extra or {}

        class H(http.server.SimpleHTTPRequestHandler):
            def translate_path(self, path):  # noqa: N802 - stdlib name
                path = path.split("?", 1)[0]
                for prefix, folder in extra.items():
                    if path.startswith(prefix):
                        return str(folder / path[len(prefix):])
                return str(directory / path.lstrip("/"))

            def log_message(self, *a):  # noqa: D401 - silence
                pass

        self.srv = socketserver.TCPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def url(self, page: str) -> str:
        return f"http://127.0.0.1:{self.port}/{page.lstrip('/')}"

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _screens(b, out: Path, key: str, width: int, seg: int, max_h: int = 24000) -> dict:
    h = int(b.evaluate("document.documentElement.scrollHeight"))
    b.set_viewport(width, min(h, 12000))
    time.sleep(1.0)
    b.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    time.sleep(1.0)
    b.evaluate("window.scrollTo(0, 0)")
    time.sleep(0.6)
    h = int(b.evaluate("document.documentElement.scrollHeight"))
    sw = int(b.evaluate("document.documentElement.scrollWidth"))
    broken = json.loads(b.evaluate("JSON.stringify([...document.images].filter(i=>!i.complete||!i.naturalWidth)"
                                   ".map(i=>i.getAttribute('src')))"))
    n = 0
    for y in range(0, min(h, max_h), seg):
        data = b.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True,
                                                 "clip": {"x": 0, "y": y, "width": width,
                                                          "height": min(seg, h - y), "scale": 1}}, timeout=60)["data"]
        (out / f"{key}-{n:02d}.png").write_bytes(base64.b64decode(data))
        n += 1
    return {"height": h, "overflow_x": sw > width, "broken_images": broken, "screens": n}


# --------------------------------------------------------------------------- site, manual, README


def _markdown_html(src: str) -> str:
    """A small GitHub-like Markdown renderer (headings, paragraphs, lists, code, images, links, tables).

    Uses the ``markdown`` package when installed; this fallback keeps the README review dependency-free."""
    try:
        import markdown  # type: ignore

        return markdown.markdown(src, extensions=["fenced_code", "tables", "sane_lists"])
    except ImportError:
        pass
    out: list[str] = []
    lines = src.splitlines()
    i = 0
    in_list = False

    def inline(t: str) -> str:
        t = html.escape(t)
        t = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img alt="\1" src="\2">', t)
        t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', t)
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        t = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", t)
        return t

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            out.append("<pre><code>" + html.escape("\n".join(lines[i + 1:j])) + "</code></pre>")
            i = j + 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            out.append(f"<h{len(m.group(1))}>{inline(m.group(2))}</h{len(m.group(1))}>")
        elif re.match(r"^\s*[-*]\s+", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>" + inline(re.sub(r"^\s*[-*]\s+", "", line)) + "</li>")
            i += 1
            continue
        elif line.startswith("|") and i + 1 < len(lines) and set(lines[i + 1].replace("|", "").strip()) <= set("-: "):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            out.append("<table>" + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>"
                                           for k, r in enumerate(rows) if k != 1) + "</table>")
            continue
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
        if in_list and not re.match(r"^\s*[-*]\s+", line):
            out.append("</ul>")
            in_list = False
        i += 1
    return "\n".join(out)


def section_site(out: Path) -> list[str]:
    from browser_harness import BrowserSession, find_browser

    d = out / "site"
    d.mkdir(parents=True, exist_ok=True)
    if not find_browser():
        return [note(d / "site-missing.png", "No Chromium found: install chromium to capture the site, manual and README.")]
    sheets: list[str] = []
    report: dict = {}
    srv = _Server(ROOT / "site")
    try:
        for width in (1440, 390):
            for theme in ("dark", "light"):
                key = f"{width}-{theme}"
                try:
                    with BrowserSession(viewport=(width, 900)) as b:
                        b.send("Emulation.setEmulatedMedia",
                               {"features": [{"name": "prefers-color-scheme", "value": theme}]})
                        b.goto(srv.url("index.html"))
                        time.sleep(0.8)
                        report[key] = _screens(b, d, key, width, 1500)
                    sheets += sorted(str(p) for p in d.glob(f"{key}-*.png"))
                except Exception as exc:  # noqa: BLE001
                    sheets.append(note(d / f"{key}-error.png", f"site {key}: {type(exc).__name__}: {exc}"))
        # the UI-style switcher strip
        try:
            sheets.append(_ui_styles(srv, out / "site_ui_styles.png"))
        except Exception as exc:  # noqa: BLE001
            sheets.append(note(out / "site_ui_styles.png", f"UI styles: {type(exc).__name__}: {exc}"))
        # five manual pages at 1440, dark
        md = out / "manual"
        md.mkdir(exist_ok=True)
        for page in MANUAL_PAGES:
            key = page.replace("/", "_").replace(".html", "")
            if not (ROOT / "site" / "manual" / page).exists():
                sheets.append(note(md / f"{key}-missing.png", f"manual page site/manual/{page} does not exist"))
                continue
            try:
                with BrowserSession(viewport=(1440, 900)) as b:
                    b.goto(srv.url(f"manual/{page}"))
                    time.sleep(0.8)
                    report[f"manual/{page}"] = _screens(b, md, key, 1440, 1200, max_h=4800)
                sheets += sorted(str(p) for p in md.glob(f"{key}-*.png"))
            except Exception as exc:  # noqa: BLE001
                sheets.append(note(md / f"{key}-error.png", f"manual {page}: {type(exc).__name__}: {exc}"))
    finally:
        srv.close()
    # README, GitHub-style column
    rd = out / "readme"
    rd.mkdir(exist_ok=True)
    try:
        src = (ROOT / "README.md").read_text(encoding="utf-8")
        src = re.sub(r"https://raw\.githubusercontent\.com/[^/]+/[^/]+/[^/]+/", "/repo/", src)
        css = ("body{background:#0d1117;color:#e6edf3;font:16px/1.5 -apple-system,'Segoe UI',Helvetica,Arial,"
               "sans-serif;margin:0}main{max-width:980px;margin:0 auto;padding:32px}h1,h2{border-bottom:1px solid "
               "#30363d;padding-bottom:.3em}code{background:#161b22;border-radius:6px;padding:.2em .4em;font:85% "
               "ui-monospace,Menlo,monospace}pre{background:#161b22;padding:16px;border-radius:6px;overflow:auto}"
               "pre code{background:none;padding:0}img{max-width:100%}a{color:#4493f8}table{border-collapse:"
               "collapse}td,th{border:1px solid #30363d;padding:6px 13px}")
        (rd / "index.html").write_text(f"<!doctype html><meta charset=utf-8><style>{css}</style><main>"
                                       f"{_markdown_html(src)}</main>", encoding="utf-8")
        srv = _Server(rd, {"/repo/": ROOT})
        try:
            with BrowserSession(viewport=(1100, 900)) as b:
                b.goto(srv.url("index.html"))
                time.sleep(1.2)
                report["readme"] = _screens(b, rd, "readme", 1100, 1200, max_h=6000)
        finally:
            srv.close()
        sheets += sorted(str(p) for p in rd.glob("readme-*.png"))
    except Exception as exc:  # noqa: BLE001
        sheets.append(note(rd / "readme-error.png", f"README: {type(exc).__name__}: {exc}"))
    (out / "site_report.json").write_text(json.dumps(report, indent=1))
    return sheets


def _ui_styles(srv: _Server, path: Path) -> str:
    import io

    from browser_harness import BrowserSession

    shots = []
    with BrowserSession(viewport=(1440, 900)) as b:
        b.goto(srv.url("index.html"))
        time.sleep(1.2)
        if not b.evaluate("!!document.querySelector('[data-ui-styles]')"):
            return note(path, "the site has no [data-ui-styles] switcher")
        b.evaluate("document.querySelector('[data-ui-styles]').scrollIntoView({block:'center'})")
        time.sleep(0.8)
        n = int(b.evaluate("document.querySelectorAll('[data-ui-styles] button').length"))
        for i in range(n):
            name = b.evaluate(f"(()=>{{const x=document.querySelectorAll('[data-ui-styles] button')[{i}];"
                              "x.click(); return x.textContent.trim()})()")
            time.sleep(0.5)
            r = json.loads(b.evaluate("(()=>{const s=document.querySelector('[data-ui-styles]');"
                                      "const r=s.getBoundingClientRect(); return JSON.stringify([r.x,r.y,r.width,r.height])})()"))
            png = base64.b64decode(b.send("Page.captureScreenshot", {"format": "png"})["data"])
            im = Image.open(io.BytesIO(png)).convert("RGB")
            x, y, w, _h = (int(v) for v in r)
            shots.append((name, im.crop((max(0, x), max(0, y - 380), min(1440, x + w), max(1, y + 10)))))
    if not shots:
        return note(path, "the UI-style switcher has no buttons")
    sheet = Image.new("RGB", (sum(s.width + 8 for _, s in shots), max(s.height for _, s in shots)), (54, 56, 64))
    x = 0
    for _, s in shots:
        sheet.paste(s, (x, 0))
        x += s.width + 8
    sheet.save(path)
    return str(path)


# --------------------------------------------------------------------------- Studio


def section_studio(out: Path) -> list[str]:
    from browser_harness import BrowserSession, find_browser

    d = out / "studio"
    d.mkdir(parents=True, exist_ok=True)
    if not find_browser():
        return [note(d / "studio-missing.png", "No Chromium found: install chromium to capture the Studio.")]
    try:
        import uvicorn

        from mode8.studio.app import create_app
    except Exception as exc:  # noqa: BLE001
        return [note(d / "studio-missing.png", f"Studio not importable: {type(exc).__name__}: {exc}")]
    sheets: list[str] = []
    with tempfile.TemporaryDirectory(prefix="mode8_review_studio_") as td:
        proj = Path(td) / "proj"
        r = subprocess.run([*CLI, "init", str(proj), "--template", "platformer", "--json"], capture_output=True,
                           text=True, timeout=300)
        if not (proj / "mode8.toml").exists():
            return [note(d / "studio-error.png", f"mode8 init failed: {(r.stdout + r.stderr)[-300:]}")]
        token = "review-token"
        app = create_app(proj, token=token, enable_watcher=False, comfy_url="http://127.0.0.1:9")
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on", access_log=False))
        th = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        th.start()
        t_end = time.monotonic() + 15
        while not server.started and time.monotonic() < t_end:
            time.sleep(0.05)
        try:
            for vw, vh in ((1280, 800), (1366, 657)):
                key = f"review_{vw}x{vh}"
                try:
                    with BrowserSession(viewport=(vw, vh)) as b:
                        b.goto(f"http://127.0.0.1:{port}/?token={token}&selftest=1&asset=hero")
                        b.wait_for("!!window.__mode8", timeout=20)
                        b.evaluate("window.__mode8.ready", timeout=30)
                        b.evaluate("window.__mode8.settle && window.__mode8.settle()", timeout=30)
                        time.sleep(0.8)
                        b.screenshot(d / f"{key}_1_landing.png")
                        sheets.append(str(d / f"{key}_1_landing.png"))
                        for tab, label in (("ai", "3_generate"), ("export", "5_export")):
                            ok = b.evaluate(f"(()=>{{const t=document.querySelector('[data-tab=\"{tab}\"]');"
                                            "if(t) t.click(); return !!t})()")
                            time.sleep(0.6)
                            p = d / f"{key}_{label}.png"
                            if ok:
                                b.screenshot(p)
                                sheets.append(str(p))
                            else:
                                sheets.append(note(p, f"Studio {vw}x{vh}: no [data-tab={tab}] control"))
                except Exception as exc:  # noqa: BLE001
                    sheets.append(note(d / f"{key}-error.png", f"Studio {vw}x{vh}: {type(exc).__name__}: {exc}"))
        finally:
            server.should_exit = True
            th.join(timeout=10)
            try:
                app.state.studio.jobs.shutdown(wait=False)
            except Exception:  # noqa: BLE001
                pass
    return sheets


# --------------------------------------------------------------------------- Godot


def section_godot(out: Path) -> list[str]:
    d = out / "godot" / "starters"
    d.mkdir(parents=True, exist_ok=True)
    godot = shutil.which("godot") or shutil.which("godot4") or os.environ.get("GODOT_BIN")
    if not godot:
        return [note(d / "godot-missing.png", "No Godot binary on PATH (godot / godot4 / GODOT_BIN): starters not captured.")]
    from mode8 import godot_project as gp

    sheets: list[str] = []
    with tempfile.TemporaryDirectory(prefix="mode8_review_godot_") as td:
        for t in TEMPLATES:
            proj = Path(td) / t
            try:
                r = subprocess.run([*CLI, "init", str(proj), "--template", t, "--json"], capture_output=True,
                                   text=True, timeout=600)
                gdir = proj / "godot"
                if not gdir.is_dir():
                    sheets.append(note(d / f"{t}-error.png", f"mode8 init --template {t}: {(r.stdout + r.stderr)[-300:]}"))
                    continue
                res = gp.capture(str(gdir), "res://main.tscn", {f"{t}_f20": 20, f"{t}_f50": 50, f"{t}_f80": 80},
                                 str(d), scale=1, godot_bin=godot)
                res4 = gp.capture(str(gdir), "res://main.tscn", {f"{t}_x4": 50}, str(d), scale=4, do_import=False,
                                  godot_bin=godot)
                for rr in (res, res4):
                    sheets += [str(p) for p in (rr.get("files") or {}).values()] if isinstance(rr.get("files"), dict) \
                        else [str(p) for p in rr.get("files") or []]
                if not (res.get("ok") and res4.get("ok")):
                    sheets.append(note(d / f"{t}-errors.png", f"{t}: {res.get('errors')} {res4.get('errors')}"[:600]))
            except Exception as exc:  # noqa: BLE001
                sheets.append(note(d / f"{t}-error.png", f"{t}: {type(exc).__name__}: {exc}"))
    return sheets


# --------------------------------------------------------------------------- CLI transcript


FIRST_RUN = (("--help",), ("doctor",), ("draft", "knight_right", "--out", "{tmp}/knight_draft.png"),
             ("tile", "grass", "--out", "{tmp}/grass.png"), ("lint", "{tmp}/knight_draft.png"),
             ("init", "{tmp}/game", "--template", "platformer"))


def section_cli(out: Path) -> list[str]:
    import pty

    d = out / "cli"
    d.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    with tempfile.TemporaryDirectory(prefix="mode8_review_cli_") as td:
        for args in FIRST_RUN:
            argv = [a.replace("{tmp}", td) for a in args]
            lines.append("$ mode8 " + " ".join(a.replace(td, "/tmp/demo") for a in argv))
            pid, fd = pty.fork()
            if pid == 0:  # child: the CLI on a terminal (human output)
                os.environ["COLUMNS"] = "100"
                os.execv(sys.executable, [*CLI, *argv])
            buf = b""
            t_end = time.monotonic() + 120
            while time.monotonic() < t_end:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
            os.waitpid(pid, 0)
            text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", buf.decode("utf-8", "replace")).replace("\r", "")
            lines.append(text.replace(td, "/tmp/demo").rstrip())
            lines.append("")
    p = d / "transcript.txt"
    p.write_text("\n".join(lines), encoding="utf-8")
    return [str(p)]


SECTIONS = {"godot": section_godot, "studio": section_studio, "site": section_site, "cli": section_cli}


def run(out: Path, names: list[str] | None = None) -> dict:
    res: dict = {}
    for name in names or list(SECTIONS):
        t0 = time.time()
        try:
            res[name] = {"sheets": SECTIONS[name](out), "secs": round(time.time() - t0, 1)}
        except Exception as exc:  # noqa: BLE001 - one surface never hides the others
            res[name] = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-1500:]}
    return res


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir(parents=True, exist_ok=True)
    picked = sys.argv[2].split(",") if len(sys.argv) > 2 else None
    print(json.dumps(run(dest, picked), indent=1)[:4000])
