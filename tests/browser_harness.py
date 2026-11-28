"""Minimal headless-Chromium harness over the Chrome DevTools Protocol (CDP).

Zero third-party browser tooling: the standard library plus ``websockets.sync.client`` (shipped
with the ``studio`` extra). Tests that need a real browser decorate themselves with
``@skip_without_browser`` and drive a page through :class:`BrowserSession`::

    @skip_without_browser
    class StudioBrowserTest(unittest.TestCase):
        def test_title(self):
            with BrowserSession() as b:
                b.goto("http://127.0.0.1:8765/")
                b.wait_for("document.querySelector('#app') !== null")
                self.assertEqual(b.evaluate("document.title"), "Mode 8 Studio")

The browser binary comes from ``$CHROMIUM_BIN`` or the first of ``chromium``,
``chromium-browser``, ``google-chrome`` (and a few common aliases) found on ``PATH``.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from collections import deque
from typing import Any

try:  # optional: only the studio extra ships websockets
    from websockets.sync.client import connect as _ws_connect
except Exception:  # pragma: no cover - exercised only when websockets is absent
    _ws_connect = None

__all__ = ["BrowserError", "BrowserSession", "JavaScriptError", "browser_available", "find_browser",
           "skip_without_browser"]

BROWSER_NAMES = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome")
_DEVTOOLS_RE = re.compile(r"DevTools listening on (ws://\S+)")
_LAUNCH_TIMEOUT = 20.0


class BrowserError(RuntimeError):
    """The browser could not be launched, or a CDP command failed or timed out."""


class JavaScriptError(BrowserError):
    """An evaluated expression threw (or its promise rejected) inside the page."""


def find_browser() -> str | None:
    """Path to a Chromium/Chrome binary: ``$CHROMIUM_BIN`` first, then ``PATH``; None if absent."""
    env = os.environ.get("CHROMIUM_BIN", "").strip()
    if env:
        resolved = shutil.which(env) or (env if os.path.isfile(env) and os.access(env, os.X_OK) else None)
        if resolved:
            return resolved
    for name in BROWSER_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


class BrowserSession:
    """One headless Chromium process with a single page target, driven over CDP.

    Use as a context manager (or call :meth:`close`): the browser process group is terminated and
    its throwaway ``--user-data-dir`` profile is removed even when a test fails half-way.
    """

    def __init__(self, headless: bool = True, viewport: tuple[int, int] = (1280, 800),
                 binary: str | None = None, launch_timeout: float = _LAUNCH_TIMEOUT):
        if _ws_connect is None:
            raise BrowserError("the 'websockets' package is not installed")
        self.binary = binary or find_browser()
        if not self.binary:
            raise BrowserError("no Chromium/Chrome binary found (set CHROMIUM_BIN)")
        self.headless = headless
        self.viewport = (int(viewport[0]), int(viewport[1]))
        self.console: list[dict[str, Any]] = []
        self._proc: subprocess.Popen | None = None
        self._ws = None
        self._ws_stack = contextlib.ExitStack()
        self._profile: str | None = None
        self._next_id = 0
        self._events: deque[dict[str, Any]] = deque()
        self._stderr_lines: list[str] = []
        self._closed = False
        try:
            self._launch(launch_timeout)
            self._attach()
        except BaseException:
            self.close()
            raise

    # ------------------------------------------------------------------ lifecycle

    def _launch(self, timeout: float) -> None:
        self._profile = tempfile.mkdtemp(prefix="mode8-cdp-")
        w, h = self.viewport
        args = [
            self.binary,
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-sync",
            "--no-first-run",
            "--no-default-browser-check",
            "--mute-audio",
            "--hide-scrollbars",
            f"--window-size={w},{h}",
            f"--user-data-dir={self._profile}",
        ]
        if self.headless:
            args.insert(1, "--headless=new")
        args.append("about:blank")
        popen_kw: dict[str, Any] = {}
        if os.name == "posix":
            popen_kw["start_new_session"] = True   # own process group: close() reaps renderers too
            env = os.environ.copy()
            env.setdefault("DBUS_SESSION_BUS_ADDRESS", "disabled:")
            popen_kw["env"] = env
        self._proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, text=True, errors="replace", **popen_kw)

        found = threading.Event()
        holder: dict[str, str] = {}

        def drain(stream) -> None:
            # Keep draining after the URL shows up so a chatty browser can never block on a full pipe.
            for line in stream:
                if len(self._stderr_lines) < 200:
                    self._stderr_lines.append(line.rstrip())
                if not found.is_set():
                    m = _DEVTOOLS_RE.search(line)
                    if m:
                        holder["url"] = m.group(1)
                        found.set()
            found.set()

        threading.Thread(target=drain, args=(self._proc.stderr,), daemon=True).start()
        if not found.wait(timeout) or "url" not in holder:
            tail = "\n".join(self._stderr_lines[-15:])
            code = self._proc.poll()
            why = f"exited with code {code}" if code is not None else f"timed out after {timeout:.0f}s"
            raise BrowserError(f"browser {why} before reporting a DevTools endpoint:\n{tail}")
        self.browser_ws_url = holder["url"]

    def _attach(self) -> None:
        # Open a fresh page target through the browser endpoint, then talk to that page directly.
        m = re.match(r"ws://([^/]+)/", self.browser_ws_url)
        if not m:
            raise BrowserError(f"unexpected DevTools URL {self.browser_ws_url!r}")
        host = m.group(1)
        # `with connect(...)` is the one spelling every websockets >= 12 accepts without a warning.
        with _ws_connect(self.browser_ws_url, max_size=None, open_timeout=10) as browser_ws:
            browser_ws.send(json.dumps({"id": 1, "method": "Target.createTarget", "params": {"url": "about:blank"}}))
            deadline = time.monotonic() + 10
            target_id = None
            while time.monotonic() < deadline:
                msg = json.loads(browser_ws.recv(timeout=max(0.01, deadline - time.monotonic())))
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise BrowserError(f"Target.createTarget failed: {msg['error']}")
                    target_id = msg["result"]["targetId"]
                    break
            if not target_id:
                raise BrowserError("Target.createTarget timed out")
        self.target_id = target_id
        self._ws = self._ws_stack.enter_context(
            _ws_connect(f"ws://{host}/devtools/page/{target_id}", max_size=None, open_timeout=10))
        self.send("Page.enable")
        self.send("Runtime.enable")
        w, h = self.viewport
        self.send("Emulation.setDeviceMetricsOverride",
                  {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False})

    def close(self) -> None:
        """Terminate the browser (whole process group) and delete the temporary profile."""
        if self._closed:
            return
        self._closed = True
        self._ws = None
        try:
            self._ws_stack.close()
        except Exception:
            pass
        proc = self._proc
        if proc is not None:
            self._signal(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._signal(proc, signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if os.name == "posix":   # stragglers (zygote, renderers) share the group
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except Exception:
                    pass
        if self._profile:
            for _ in range(20):   # a dying renderer may still flush into the profile for a moment
                shutil.rmtree(self._profile, ignore_errors=True)
                if not os.path.exists(self._profile):
                    break
                time.sleep(0.1)
            self._profile = None

    @staticmethod
    def _signal(proc: subprocess.Popen, sig: int) -> None:
        if proc.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(proc.pid, sig)
            elif sig == getattr(signal, "SIGKILL", None):
                proc.kill()
            else:
                proc.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def __enter__(self) -> "BrowserSession":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self):  # best effort if a caller forgot close()
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ CDP plumbing

    def _recv(self, timeout: float) -> dict[str, Any]:
        if self._ws is None:
            raise BrowserError("browser session is closed")
        try:
            raw = self._ws.recv(timeout=max(0.001, timeout))
        except TimeoutError:
            raise
        except Exception as exc:
            raise BrowserError(f"DevTools connection lost: {exc}") from exc
        msg = json.loads(raw)
        if msg.get("method") == "Runtime.consoleAPICalled":
            p = msg.get("params", {})
            self.console.append({"type": p.get("type"),
                                 "args": [a.get("value", a.get("description")) for a in p.get("args", [])]})
        return msg

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        """Send one CDP command and return its ``result``; events received meanwhile are queued."""
        if self._ws is None:
            raise BrowserError("browser session is closed")
        self._next_id += 1
        cid = self._next_id
        self._ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrowserError(f"CDP command {method} timed out after {timeout:.1f}s")
            try:
                msg = self._recv(left)
            except TimeoutError:
                continue
            if msg.get("id") == cid:
                if "error" in msg:
                    raise BrowserError(f"{method} failed: {msg['error'].get('message', msg['error'])}")
                return msg.get("result", {})
            if "method" in msg:
                self._events.append(msg)

    def wait_event(self, method: str, timeout: float = 15.0) -> dict[str, Any]:
        """Block until the CDP event ``method`` arrives (already-queued events count); return its params."""
        for i, ev in enumerate(self._events):
            if ev.get("method") == method:
                del self._events[i]
                return ev.get("params", {})
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrowserError(f"timed out after {timeout:.1f}s waiting for {method}")
            try:
                msg = self._recv(left)
            except TimeoutError:
                continue
            if msg.get("method") == method:
                return msg.get("params", {})
            if "method" in msg:
                self._events.append(msg)

    # ------------------------------------------------------------------ page API

    def goto(self, url: str, timeout: float = 15.0) -> None:
        """Navigate the page and wait for its load event (raises on navigation errors / timeout)."""
        self._events = deque(ev for ev in self._events if ev.get("method") != "Page.loadEventFired")
        result = self.send("Page.navigate", {"url": url}, timeout=timeout)
        if result.get("errorText"):
            raise BrowserError(f"navigation to {url} failed: {result['errorText']}")
        try:
            self.wait_event("Page.loadEventFired", timeout=timeout)
        except BrowserError:
            # Same-document navigations (hash changes) fire no load event; accept a settled document.
            if self.evaluate("document.readyState") != "complete":
                raise

    def evaluate(self, expr: str, await_promise: bool = True, timeout: float = 15.0) -> Any:
        """Evaluate ``expr`` in the page and return its JSON value; raise JavaScriptError if it throws."""
        result = self.send("Runtime.evaluate", {
            "expression": expr,
            "returnByValue": True,
            "awaitPromise": await_promise,
            "userGesture": True,
        }, timeout=timeout)
        details = result.get("exceptionDetails")
        if details:
            exc = details.get("exception") or {}
            text = exc.get("description") or exc.get("value") or details.get("text") or "JavaScript exception"
            raise JavaScriptError(f"{text}\n  in: {expr[:200]}")
        value = result.get("result", {})
        if value.get("type") == "undefined":
            return None
        return value.get("value")

    def wait_for(self, expr: str, timeout: float = 10.0, interval: float = 0.05) -> Any:
        """Poll ``expr`` until it is truthy and return that value; raise BrowserError on timeout.

        Exceptions thrown while polling (e.g. the element does not exist yet) count as "not yet";
        the last one is reported if the deadline passes.
        """
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while True:
            try:
                value = self.evaluate(expr)
                if value:
                    return value
                last_error = None
            except JavaScriptError as exc:
                last_error = exc
            if time.monotonic() >= deadline:
                detail = f" (last error: {last_error})" if last_error else ""
                raise BrowserError(f"timed out after {timeout:.1f}s waiting for: {expr[:200]}{detail}")
            time.sleep(interval)

    def screenshot(self, path: str | os.PathLike | None = None) -> bytes:
        """PNG of the current viewport; also written to ``path`` when given."""
        data = base64.b64decode(self.send("Page.captureScreenshot", {"format": "png"}, timeout=30)["data"])
        if path is not None:
            with open(path, "wb") as fh:
                fh.write(data)
        return data


@functools.lru_cache(maxsize=1)
def _probe() -> str | None:
    """None when a browser session can be opened here, else the reason it cannot (cached)."""
    if _ws_connect is None:
        return "websockets is not installed"
    if not find_browser():
        return "no Chromium/Chrome binary found (set CHROMIUM_BIN)"
    try:
        with BrowserSession() as b:
            if b.evaluate("1 + 1") != 2:
                return "browser evaluated 1 + 1 incorrectly"
    except Exception as exc:  # any launch/attach failure means "skip", never "error"
        return f"browser cannot launch: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}"
    return None


def browser_available() -> bool:
    return _probe() is None


def skip_without_browser(obj):
    """Skip a test method or TestCase class unless headless Chromium + websockets actually work.

    The cheap checks (binary on PATH, websockets importable) run at decoration time; the real
    launch probe runs once, lazily, when the first decorated test starts.
    """
    if _ws_connect is None:
        return unittest.skip("websockets is not installed")(obj)
    if not find_browser():
        return unittest.skip("no Chromium/Chrome binary found (set CHROMIUM_BIN)")(obj)

    if isinstance(obj, type):
        original = obj.__dict__.get("setUpClass")

        @classmethod
        def setUpClass(cls):
            reason = _probe()
            if reason:
                raise unittest.SkipTest(reason)
            if original is not None:
                original.__get__(None, cls)()
            else:
                super(obj, cls).setUpClass()

        obj.setUpClass = setUpClass
        return obj

    @functools.wraps(obj)
    def wrapper(*args, **kwargs):
        reason = _probe()
        if reason:
            raise unittest.SkipTest(reason)
        return obj(*args, **kwargs)

    return wrapper
