#!/usr/bin/env python3
"""Run every command block of the Mode 8 manual, and record what it prints.

Usage (from the repository root, with an interpreter that can import ``mode8``)::

    python docs/manual/_tools/transcripts.py --check            # run every block, fail on any difference
    python docs/manual/_tools/transcripts.py --write            # run every block, record the output in place
    python docs/manual/_tools/transcripts.py --write --comfy    # also run the blocks that need ComfyUI (GPU)
    python docs/manual/_tools/transcripts.py --check --page make/terrain.md

The manual's Markdown is the record: a ```bash block whose lines start with ``$ `` is a terminal transcript,
and the lines after each command are what that command printed when this script last ran it. A ```bash
block without ``$ `` is a list of commands that run without showing their output. Nothing on a page is typed
by hand: ``--write`` runs the commands and writes their output under them, ``--check`` runs them again and
fails when the output, the exit code or the command no longer matches. So a page can never show an output
the current code does not print.

How a page runs
---------------
Each page runs in a fresh sandbox (``HOME`` is a temporary folder, the working directory starts at
``~/work``), its blocks in order, as one shell session: ``cd`` and ``export`` carry over to the next
command, everything else runs in ``bash``. A page can split into independent sessions with ``session=NAME``.
Output is recorded as a person sees it on a terminal: the human summary (``MODE8_FORMAT=human``,
``NO_COLOR=1``, ``MODE8_WIDTH=80``) unless the command asks for ``--json`` or sends ``mode8``'s output into a
pipe or a file (where it prints JSON, as it does for you). Two things are rewritten for display, never anything else: the sandbox's home folder is shown as
``/home/you``, and a JSON report is pretty-printed (the CLI prints it on one line).

Fence attributes (after the language, e.g. ```` ```bash exit=1 ````):

  ``session=NAME``   run in a separate sandbox (default: ``main``)
  ``exit=N``         the block's last command exits with N (default 0; every other command must exit 0)
  ``norun=REASON``   never run: ``install`` (installs software, needs the network), ``editor`` (opens a GUI)
                     or ``server`` (starts a program that runs until stopped, such as ComfyUI).
                     ``mode8`` commands in it are still checked against ``mode8 schema`` by build_manual.py
  ``file=PATH``      (any language) write the block's text to PATH in the session before the next command
  ``run``            (python) run the block as a script in the session
  ``hidden``         (bash) run it but do not show it: puts the sandbox in the state a step that cannot run here
                     leaves on your machine (a ComfyUI folder after its install). Use it rarely

Blocks that need ComfyUI
------------------------
``mode8 gen``, ``inpaint``, ``doctor`` and ``cast`` (without ``--dry-run``) need a running ComfyUI and a
GPU. ``--check`` still runs them, against a closed port, which proves the command parses and its inputs
exist (they must end in the backend error, exit 3, or for ``doctor`` exit 1); then it puts a stand-in at
their ``--out`` so the commands after them can run, and it compares no output from that point of the
session on. Those outputs are recorded only by ``--write --comfy`` on a machine with ComfyUI (one GPU job
at a time: wrap the call in the GPU lock). Until then such a block shows its commands with no output and is
reported as pending. Two kinds of ComfyUI block are recorded without a GPU because no render decides what they
print: one marked ``exit=2`` (a mistake in the input, caught before ComfyUI is contacted), and one that names an
explicit ``--comfy-url`` where nothing answers and is marked ``exit=3`` (``doctor``: ``exit=1``). ``--keep DIR``
copies each session's ``~/work`` afterwards, so the manual's images can be taken from the files a ``--comfy``
run made. ``mode8 setup`` runs with ``--dry-run`` added (show a real download in a plain block), and
``mode8 studio`` is stopped as soon as it prints its ready line (on a free port, shown as the default one).

``MODE8_MANUAL_CODE=DIR`` runs the ``mode8`` package found in DIR instead of this checkout's (a frozen copy, while
other work changes the tree).

The reference pages that ``gen_reference.py`` generates from ``mode8 schema`` are not run (their commands are the
schema's own examples; build_manual.py checks every one against the schema). Every other page is.

Every recorded block also gets an entry in ``transcripts.lock.json`` (commands, exit codes, how it was
recorded, the Mode 8 version and a fingerprint of the code and of each command's schema), which
``build_manual.py --check --no-run`` uses to spot a transcript older than the code without running it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MANUAL = REPO / "docs" / "manual"
CODE = Path(os.environ.get("MODE8_MANUAL_CODE") or REPO)   # the folder holding the mode8 package to run
LOCK = Path(__file__).resolve().parent / "transcripts.lock.json"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
TOOL = "docs/manual/_tools/transcripts.py"
DISPLAY_HOME = "/home/you"
CLOSED_URL = "http://127.0.0.1:9"          # nothing listens on the discard port: a fast "not reachable"
COMFY_COMMANDS = {"gen", "inpaint", "doctor", "cast"}
NORUN_REASONS = {"install", "editor", "server"}
STUDIO_DEFAULT_PORT = 8420
TIMEOUT = 300
COMFY_TIMEOUT = 600
KEEP: Path | None = None                   # --keep DIR: copy every session's ~/work there after the run

FENCE = re.compile(r"^( *)(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)((?:[ \t]+[\w-]+(?:=[^\s`]+)?)*)[ \t]*$")
ATTR = re.compile(r"([\w-]+)(?:=([^\s`]+))?")


# ============================================================================================ parsing

def parse_attrs(text: str) -> dict[str, str]:
    return {m.group(1): (m.group(2) if m.group(2) is not None else "") for m in ATTR.finditer(text or "")}


@dataclass
class Command:
    lines: list[str]                       # as written, "$ " included on the first line of a transcript
    output: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """The command as bash runs it (continuations joined, the "$ " prompt removed)."""
        first = self.lines[0][2:] if self.lines[0].startswith("$ ") else self.lines[0]
        return "\n".join([first] + self.lines[1:])

    @property
    def flat(self) -> str:
        return re.sub(r"\s*\\\n\s*", " ", self.text).strip()


@dataclass
class Block:
    page: str
    index: int                             # 0-based among the page's fenced blocks
    start: int                             # line index of the opening fence
    end: int                               # line index of the closing fence
    lang: str
    attrs: dict[str, str]
    body: list[str]
    transcript: bool = False
    commands: list[Command] = field(default_factory=list)
    indent: int = 0

    @property
    def session(self) -> str:
        return self.attrs.get("session") or "main"

    @property
    def runs(self) -> bool:
        return self.lang == "bash" and "norun" not in self.attrs

    @property
    def key(self) -> str:
        return f"{self.page}#{self.index}"

    def sha(self) -> str:
        return hashlib.sha256("\n".join(c.flat for c in self.commands).encode()).hexdigest()[:16]


def split_commands(body: list[str], transcript: bool) -> list[Command]:
    out: list[Command] = []
    cont = False
    for line in body:
        if transcript:
            if line.startswith("$ "):
                out.append(Command([line]))
                cont = line.rstrip().endswith("\\")
            elif cont and out:
                out[-1].lines.append(line)
                cont = line.rstrip().endswith("\\")
            elif out:
                out[-1].output.append(line)
        else:
            stripped = line.strip()
            if cont and out:
                out[-1].lines.append(line)
                cont = stripped.endswith("\\")
                continue
            if not stripped or stripped.startswith("#"):
                continue
            out.append(Command([line]))
            cont = stripped.endswith("\\")
    for c in out:
        while c.output and not c.output[-1].strip():
            c.output.pop()
    return out


def parse_page(path: Path) -> tuple[list[str], list[Block]]:
    rel = path.relative_to(MANUAL).as_posix()
    lines = path.read_text(encoding="utf-8").split("\n")
    blocks: list[Block] = []
    i = 0
    while i < len(lines):
        m = FENCE.match(lines[i])
        if not m:
            i += 1
            continue
        indent, marker, lang = len(m.group(1)), m.group(2), m.group(3).lower()
        j = i + 1
        while j < len(lines) and not (lines[j].strip().startswith(marker[0] * len(marker))
                                      and not lines[j].strip().strip(marker[0])):
            j += 1
        body = [ln[indent:] if ln[:indent].strip() == "" else ln for ln in lines[i + 1:j]]   # a fence in a list item
        b = Block(rel, len(blocks), i, j, lang, parse_attrs(m.group(4)), body)
        b.indent = indent
        if lang == "bash":
            b.transcript = any(ln.startswith("$ ") for ln in body)
            b.commands = split_commands(body, b.transcript)
        blocks.append(b)
        i = j + 1
    return lines, blocks


def generated(path: Path) -> bool:
    """A reference page gen_reference.py writes from `mode8 schema`: its commands are the schema's own examples,
    checked against the schema by build_manual.py, and it is not run here."""
    head = path.read_text(encoding="utf-8")[:2000]
    return "is generated from" in head and "_tools/gen_reference.py" in head


def manual_pages(only: list[str] | None = None) -> list[Path]:
    pages = []
    for path in sorted(MANUAL.rglob("*.md")):
        rel = path.relative_to(MANUAL).as_posix()
        if any(part.startswith("_") for part in rel.split("/")[:-1]) or generated(path):
            continue                       # _tools/ and the like; a top-level _*.md (the kitchen sink) runs
        if only and rel not in only:
            continue
        pages.append(path)
    return pages


# ============================================================================================ commands

def mode8_argv(cmd: str) -> list[list[str]]:
    """The argv of every ``mode8`` call in a shell command line (pipes and ``&&`` split it)."""
    out = []
    try:
        tokens = shlex.split(cmd, comments=True)
    except ValueError:
        return out
    seg: list[str] = []
    for tok in tokens + [";"]:
        if tok in ("|", "||", "&&", ";", ">", ">>", "2>", "<"):
            if seg and seg[0] == "mode8":
                out.append(seg)
            seg = [] if tok not in (">", ">>", "2>", "<") else ["<redirect>"]
            continue
        if seg == ["<redirect>"]:
            seg = ["<after-redirect>"]
            continue
        seg.append(tok)
    return out


def subcommand(argv: list[str]) -> str | None:
    for tok in argv[1:]:
        if not tok.startswith("-"):
            return tok
    return None


def command_kind(cmd: str) -> str:
    """offline | comfy | setup | studio for one shell command."""
    for argv in mode8_argv(cmd):
        sub = subcommand(argv)
        if sub in COMFY_COMMANDS and not (sub == "cast" and "--dry-run" in argv):
            return "comfy"
        if sub == "setup" and "--dry-run" not in argv:
            return "setup"
        if sub == "studio":
            return "studio"
    return "offline"


def option(argv: list[str], flag: str) -> str | None:
    for i, tok in enumerate(argv):
        if tok == flag and i + 1 < len(argv):
            return argv[i + 1]
        if tok.startswith(flag + "="):
            return tok.split("=", 1)[1]
    return None


# ============================================================================================ display

def pretty_json(value, indent: int = 0, width: int = 80, lead: int = 0) -> str:
    """JSON with short containers on one line and long ones broken one item per line (``lead``: the
    characters already on the line before the value)."""
    flat = json.dumps(value, ensure_ascii=False)
    pad = " " * indent
    if lead + len(flat) <= width or not isinstance(value, (dict, list)) or not value:
        return flat
    inner = " " * (indent + 2)
    if isinstance(value, dict):
        items = []
        for k, v in value.items():
            head = f"{inner}{json.dumps(k, ensure_ascii=False)}: "
            items.append(head + pretty_json(v, indent + 2, width, len(head)))
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if all(not isinstance(v, (dict, list)) for v in value):
        rows, cur = [], ""
        for v in value:
            piece = json.dumps(v, ensure_ascii=False)
            if cur and len(inner) + len(cur) + len(piece) + 2 > width:
                rows.append(cur + ",")
                cur = piece
            else:
                cur = f"{cur}, {piece}" if cur else piece
        rows.append(cur)
        return "[\n" + "\n".join(inner + r for r in rows) + "\n" + pad + "]"
    return "[\n" + ",\n".join(inner + pretty_json(v, indent + 2, width, len(inner)) for v in value) + "\n" + pad + "]"


def display(text: str, home: str, port: int | None = None) -> list[str]:
    """What a command printed, as the manual shows it."""
    text = text.replace("\r\n", "\n").replace(home, DISPLAY_HOME)
    if port is not None:
        text = re.sub(rf"(?<=[:=]){port}\b", str(STUDIO_DEFAULT_PORT), text)
        text = text.replace(f'"port": {port}', f'"port": {STUDIO_DEFAULT_PORT}')
    lines = [ln.rstrip().expandtabs(8) for ln in text.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    out = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                out.extend(pretty_json(json.loads(s)).split("\n"))
                continue
            except ValueError:
                pass
        out.append(ln)
    return out


VOLATILE = [
    (re.compile(r"\b\d{8}T\d{6,12}-[0-9a-f]{8}\b"), "<entry>"),          # journal entry ids
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"), "<time>"),
    (re.compile(r"\b1[6-9]\d{8}(?:\.\d+)?\b"), "<epoch>"),
    (re.compile(r"\bPython \d+\.\d+\.\d+"), "Python <version>"),
    (re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|s|sec|min)\b"), "<duration>"),
    (re.compile(r'("(?:elapsed|duration|took|seconds)[a-z_]*"\s*:\s*)[\d.]+'), r"\1<n>"),
    (re.compile(r"\b[0-9a-f]{12,64}\b"), "<hex>"),
    (re.compile(r"(token[=\":\s]+\"?)[A-Za-z0-9_-]{16,}"), r"\1<token>"),
]


def masked(lines: list[str]) -> list[str]:
    out = []
    for ln in lines:
        for rx, rep in VOLATILE:
            ln = rx.sub(rep, ln)
        out.append(ln)
    return out


# ============================================================================================ sandbox

def code_fingerprint() -> str:
    h = hashlib.sha256()
    for path in sorted((CODE / "mode8").rglob("*")):
        if path.is_file() and path.suffix in (".py", ".json", ".gpl", ".hex", ".txt", ".toml", ".tscn", ".gd",
                                               ".tres", ".shader", ".gdshader") and "__pycache__" not in path.parts:
            h.update(path.relative_to(CODE).as_posix().encode())
            h.update(path.read_bytes())
    return h.hexdigest()[:16]


def mode8_version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (CODE / "mode8" / "__init__.py").read_text())
    return m.group(1) if m else "?"


_SCHEMA: dict | None = None


def schema() -> dict:
    global _SCHEMA
    if _SCHEMA is None:
        proc = subprocess.run([sys.executable, "-c", "import json, sys; from mode8.schema import build_schema; "
                               "json.dump(build_schema(), sys.stdout)"], cwd=CODE, capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": str(CODE)})
        if proc.returncode:
            raise SystemExit(f"{TOOL}: cannot import mode8 from {CODE} with {sys.executable}:\n{proc.stderr[-800:]}")
        _SCHEMA = json.loads(proc.stdout)
    return _SCHEMA


def schema_hashes(block: Block) -> dict[str, str]:
    out = {}
    commands = schema()["cli"]["commands"]
    for c in block.commands:
        for argv in mode8_argv(c.flat):
            sub = subcommand(argv)
            if sub in commands:
                out[sub] = hashlib.sha256(json.dumps(commands[sub], sort_keys=True).encode()).hexdigest()[:12]
    return dict(sorted(out.items()))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Session:
    def __init__(self, base: Path, comfy: bool):
        self.root = base
        self.home = base / "you"
        self.cwd = self.home / "work"
        self.bin = base / "bin"
        for d in (self.cwd, self.bin, base / "tmp"):
            d.mkdir(parents=True, exist_ok=True)
        launcher = self.bin / "mode8"
        launcher.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable)
                            + " -c 'import sys; from mode8.cli import main; sys.exit(main())' \"$@\"\n")
        launcher.chmod(0o755)
        if FIXTURES.is_dir():
            shutil.copytree(FIXTURES, self.home / "Downloads")   # "an image you downloaded"
        # what a terminal does that a pipe does not: `ls` prints columns
        (base / "bashrc").write_text('ls() { command ls -C "$@"; }\n')
        self.env = {
            "PATH": os.pathsep.join([str(self.bin), str(Path(sys.executable).parent), "/usr/local/bin", "/usr/bin",
                                     "/bin"]),
            "HOME": str(self.home), "TMPDIR": str(base / "tmp"), "PYTHONPATH": str(CODE),
            "PYTHONHASHSEED": "0", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC", "NO_COLOR": "1", "TERM": "dumb",
            "MODE8_WIDTH": "80", "COLUMNS": "80", "BROWSER": "true", "BASH_ENV": str(base / "bashrc"),
        }
        if comfy:
            for k in ("COMFY_URL", "MODE8_COMFY_START"):
                if os.environ.get(k):
                    self.env[k] = os.environ[k]
        self.comfy = comfy
        self.last = 0

    def _path(self, arg: str) -> Path:
        arg = os.path.expanduser(arg.replace("~", str(self.home), 1)) if arg.startswith("~") else arg
        return (self.cwd / arg).resolve()

    def write_file(self, rel: str, text: str) -> None:
        path = self._path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")

    def run(self, cmd: str, kind: str) -> tuple[int, str, int | None]:
        """Run one command; returns (exit code, output, the free port a Studio was moved to)."""
        flat = re.sub(r"\\\n\s*", " ", cmd).strip()
        m = re.fullmatch(r"cd\s+(\S+)", flat)
        if m:
            target = self._path(m.group(1))
            if not target.is_dir():
                return 1, f"bash: cd: {m.group(1)}: No such file or directory", None
            self.cwd = target
            self.last = 0
            return 0, "", None
        m = re.fullmatch(r"export\s+([A-Za-z_]\w*)=(.*)", flat)
        if m:
            self.env[m.group(1)] = " ".join(shlex.split(m.group(2))) if m.group(2) else ""
            return 0, "", None
        env = dict(self.env)
        if command_kind(flat) == "comfy" and not self.comfy:
            env["COMFY_URL"] = CLOSED_URL           # an explicit --comfy-url still wins, as it does for you
        # on a terminal mode8 prints its human summary; into a pipe or a file, its JSON report
        piped = bool(re.search(r"(?<!\|)\|(?!\|)|(?<![2&])>", flat))
        if not piped:
            env["MODE8_FORMAT"] = "human"
        port = None
        if kind == "studio":
            return self._serve(cmd, env)
        if kind == "setup":
            cmd = cmd + " --dry-run"
        script = f"(exit {self.last}); {cmd}"
        limit = COMFY_TIMEOUT if kind == "comfy" else TIMEOUT
        try:
            proc = subprocess.run(["bash", "-c", script], cwd=self.cwd, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=limit)
            code, out = proc.returncode, proc.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired as exc:
            code, out = 124, (exc.stdout or b"").decode("utf-8", "replace") + f"\n[timed out after {limit} s]"
        self.last = code
        return code, out, port

    def _serve(self, cmd: str, env: dict) -> tuple[int, str, int | None]:
        argv = shlex.split(re.sub(r"\\\n\s*", " ", cmd))
        port = None
        if "--port" not in argv:
            port = free_port()
            cmd += f" --port {port}"
        if "--no-browser" not in argv:
            cmd += " --no-browser"
        proc = subprocess.Popen(["bash", "-c", "exec " + cmd], cwd=self.cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        lines: list[str] = []

        def read() -> None:                         # warnings may come first; stop at the ready line
            for _ in range(20):
                line = proc.stdout.readline()
                if not line:
                    return
                lines.append(line.decode("utf-8", "replace"))
                if line.lstrip().startswith(b"{"):
                    return

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(60)
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        ok = bool(lines) and lines[-1].lstrip().startswith('{"ok": true')
        self.last = 0 if ok else 1
        return self.last, "".join(lines) or "[the server printed nothing]", port


# ============================================================================================ running

@dataclass
class Result:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    lock: dict[str, dict] = field(default_factory=dict)
    changed: bool = False
    counts: dict[str, int] = field(default_factory=lambda: {"blocks": 0, "commands": 0, "compared": 0,
                                                            "comfy": 0, "pending": 0, "norun": 0})


def reachable(url: str) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(url.rstrip("/") + "/system_stats", timeout=1.5):
            return True
    except Exception:
        return False


def offline_faithful(block: Block) -> bool:
    """A ComfyUI block whose shown result never depends on a render: it fails on its input (``exit=2``), or it
    names an explicit ``--comfy-url`` where nothing answers and shows that failure (``exit=3``, doctor ``exit=1``)."""
    want = block.attrs.get("exit", "0")
    if want == "2":
        return True
    for c in block.commands:
        for argv in mode8_argv(c.flat):
            if subcommand(argv) not in COMFY_COMMANDS:
                continue
            url = option(argv, "--comfy-url")
            if not url or want not in ("1", "3") or reachable(url):
                return False
    return want in ("1", "3")


def stand_in(session: Session, argv: list[str]) -> None:
    """A stand-in output for a ComfyUI command that did not render, so the commands after it can run."""
    out = option(argv, "--out")
    if not out:
        return
    dest = session._path(out)
    if dest.exists():
        return
    src = option(argv, "--draft") or option(argv, "--ref")
    if subcommand(argv) == "inpaint":
        pos = [a for a in argv[2:] if not a.startswith("-")]
        src = pos[0] if pos else None
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src and session._path(src).is_file():
        shutil.copyfile(session._path(src), dest)
        return
    size = option(argv, "--size") or "32x32"
    subprocess.run(["bash", "-c", f"mode8 draft slime --size {shlex.quote(size)} --out {shlex.quote(str(dest))}"],
                   cwd=session.cwd, env={**session.env, "MODE8_FORMAT": "json"}, capture_output=True)


def run_page(path: Path, mode: str, comfy: bool, old_lock: dict, fingerprint: str, version: str) -> Result:
    res = Result()
    lines, blocks = parse_page(path)
    rel = path.relative_to(MANUAL).as_posix()
    edits: dict[int, list[str]] = {}                   # block index -> new body
    sessions: dict[str, Session] = {}
    tainted: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(prefix="mode8-manual-") as tmp:
        for b in blocks:
            if b.lang != "bash" and "file" in b.attrs:
                s = sessions.get(b.session) or sessions.setdefault(b.session, Session(Path(tmp) / b.session, comfy))
                s.write_file(b.attrs["file"], "\n".join(b.body))
                continue
            if b.lang == "python" and "run" in b.attrs:
                s = sessions.get(b.session) or sessions.setdefault(b.session, Session(Path(tmp) / b.session, comfy))
                script = Path(tmp) / f"block{b.index}.py"
                script.write_text("\n".join(b.body) + "\n")
                code, out, _ = s.run(f"python {shlex.quote(str(script))}", "offline")
                if code:
                    res.errors.append(f"{rel}:{b.start + 1}: the python block exits {code}:\n{out[-600:]}")
                continue
            if b.lang != "bash":
                continue
            res.counts["blocks"] += 1
            if "norun" in b.attrs:
                res.counts["norun"] += 1
                if b.attrs["norun"] not in NORUN_REASONS:
                    res.errors.append(f"{rel}:{b.start + 1}: norun={b.attrs['norun']!r} is not one of "
                                      f"{', '.join(sorted(NORUN_REASONS))}")
                continue
            if not b.commands:
                res.errors.append(f"{rel}:{b.start + 1}: a bash block with no command")
                continue
            s = sessions.get(b.session) or sessions.setdefault(b.session, Session(Path(tmp) / b.session, comfy))
            kinds = [command_kind(c.flat) for c in b.commands]
            if not comfy and "comfy" in kinds and offline_faithful(b):
                kinds = ["offline" if k == "comfy" else k for k in kinds]   # ends before any render: real here
            if b.transcript and "setup" in kinds:
                res.errors.append(f"{rel}:{b.start + 1}: show `mode8 setup` (a download) in a plain block; a "
                                  f"transcript can show `mode8 setup --dry-run`")
            needs_comfy = "comfy" in kinds
            was_tainted = tainted.get(b.session, False)
            if needs_comfy:
                res.counts["comfy"] += 1
            real = comfy or not (needs_comfy or was_tainted)     # is this run's output the one to show?
            want_exit = int(b.attrs.get("exit", "0") or 0)
            new_body: list[str] = []
            exits: list[int] = []
            for n, (c, kind) in enumerate(zip(b.commands, kinds)):
                res.counts["commands"] += 1
                code, out, port = s.run(c.text, kind)
                exits.append(code)
                last = n == len(b.commands) - 1
                expected = want_exit if last else 0
                where = f"{rel}:{b.start + 2 + b.body.index(c.lines[0])}"
                if kind == "comfy" and not comfy:
                    for argv in mode8_argv(c.flat):
                        if subcommand(argv) in COMFY_COMMANDS:
                            want = 1 if subcommand(argv) == "doctor" else 3
                            if code != want:
                                res.errors.append(f"{where}: `{c.flat}` should reach the backend (exit {want} with "
                                                  f"no ComfyUI) but exits {code}:\n{out.strip()[-600:]}")
                            stand_in(s, argv)
                    tainted[b.session] = True
                elif code != expected and not (not real and {code, expected} <= {0, 1}):
                    # (after a stand-in, a check's verdict on the stand-in means nothing; 2 and 3 still do)
                    res.errors.append(f"{where}: `{c.flat}` exits {code}, the page expects {expected}:\n"
                                      f"{out.strip()[-800:]}")
                shown = display(out, str(s.home), port) if b.transcript else []
                new_body.extend(c.lines)
                if real:
                    new_body.extend(shown)
                    if b.transcript and mode == "check" and masked(shown) != masked(c.output):
                        res.errors.append(f"{where}: the output of `{c.flat}` changed; review it, then run: "
                                          f"python {TOOL} --write --page {rel}\n" + _diff(c.output, shown))
                    elif b.transcript:
                        res.counts["compared"] += 1
                else:
                    new_body.extend(c.output)               # keep what a ComfyUI run recorded, if anything
            if needs_comfy:
                tainted[b.session] = True
            entry = {"line": b.start + 1, "session": b.session, "commands": b.sha(), "exit": exits,
                     "needs": "comfy" if (needs_comfy or was_tainted) else "cpu",
                     "recorded": "comfy" if comfy else ("cpu" if real else None),
                     "mode8": version, "code": fingerprint, "schema": schema_hashes(b)}
            old = old_lock.get(b.key)
            if not real:
                if old and old.get("commands") == b.sha() and old.get("recorded") == "comfy":
                    entry.update({k: old[k] for k in ("recorded", "mode8", "code", "schema", "exit") if k in old})
                    if old.get("schema") != entry["schema"] and mode == "check":
                        res.errors.append(f"{rel}:{b.start + 1}: a command in this ComfyUI block changed its flags "
                                          f"since it was recorded; re-record it with --write --comfy")
                elif b.transcript and (needs_comfy or any(c.output for c in b.commands) or was_tainted):
                    res.counts["pending"] += 1
                    entry["recorded"] = None
                    res.warnings.append(f"{rel}:{b.start + 1}: needs ComfyUI; its output is recorded by "
                                        f"`{TOOL} --write --comfy` (pending)")
                    if any(c.output for c in b.commands) and mode == "check":
                        res.errors.append(f"{rel}:{b.start + 1}: shows output that no ComfyUI run recorded")
            if not b.transcript:
                entry["recorded"] = "comfy" if comfy else "cpu"           # nothing to show; it ran
            res.lock[b.key] = entry
            if b.transcript and new_body != b.body:
                edits[b.index] = new_body
        if KEEP:                                   # the files each session made, for the manual's media
            for name, sess in sessions.items():
                dest = KEEP / rel[:-3] / name
                shutil.rmtree(dest, ignore_errors=True)
                shutil.copytree(sess.home / "work", dest, symlinks=True)
    if mode == "write" and edits:
        out_lines: list[str] = []
        prev = 0
        for b in blocks:
            if b.index in edits:
                out_lines.extend(lines[prev:b.start + 1])
                out_lines.extend((" " * b.indent + ln) if ln else ln for ln in edits[b.index])
                prev = b.end
        out_lines.extend(lines[prev:])
        path.write_text("\n".join(out_lines), encoding="utf-8")
        res.changed = True
    return res


def _diff(old: list[str], new: list[str]) -> str:
    import difflib

    lines = list(difflib.unified_diff(old, new, "recorded", "now", lineterm="", n=1))
    return "\n".join(lines[:40]) + ("\n..." if len(lines) > 40 else "")


def load_lock() -> dict:
    try:
        return json.loads(LOCK.read_text(encoding="utf-8")).get("blocks", {})
    except (OSError, ValueError):
        return {}


def run(mode: str, pages: list[Path], comfy: bool = False, jobs: int = 8) -> Result:
    old = load_lock()
    fingerprint, version = code_fingerprint(), mode8_version()
    schema()                                            # fail early when mode8 cannot be imported
    total = Result()
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(pool.map(lambda p: run_page(p, mode, comfy, old, fingerprint, version), pages))
    for r in results:
        total.errors += r.errors
        total.warnings += r.warnings
        total.lock.update(r.lock)
        total.changed |= r.changed
        for k, v in r.counts.items():
            total.counts[k] += v
    if mode == "write":
        import fcntl

        names = {p.relative_to(MANUAL).as_posix() for p in pages}
        mutex_path = Path(tempfile.gettempdir()) / "mode8-manual-transcripts.mutex"
        with open(mutex_path, "w") as mutex:                    # several writers may run at once
            fcntl.flock(mutex, fcntl.LOCK_EX)
            current = load_lock()
            runnable = {q.relative_to(MANUAL).as_posix() for q in manual_pages()}
            keep = {k: v for k, v in current.items() if k.split("#")[0] not in names
                    and k.split("#")[0] in runnable}
            merged = dict(sorted({**keep, **total.lock}.items(), key=lambda kv: (kv[0].split("#")[0],
                                                                                 int(kv[0].split("#")[1]))))
            rows = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False, sort_keys=True)}"
                               for k, v in merged.items())
            LOCK.write_text(f'{{\n "about": {json.dumps(f"Written by {TOOL}; see its docstring.")},\n'
                            f' "blocks": {{\n{rows}\n }}\n}}\n', encoding="utf-8")
    return total


def stale_without_running(pages: list[Path]) -> tuple[list[str], list[str]]:
    """(errors, warnings) from the lock alone: commands edited since recording, code newer than a record."""
    lock = load_lock()
    fingerprint = code_fingerprint()
    errors, warnings = [], []
    for path in pages:
        _lines, blocks = parse_page(path)
        for b in blocks:
            if not b.runs or not b.commands:
                continue
            entry = lock.get(b.key)
            where = f"{b.page}:{b.start + 1}"
            if entry is None or entry.get("commands") != b.sha():
                errors.append(f"{where}: this block was never run as written; run: python {TOOL} --write")
            elif entry.get("recorded") is None:
                warnings.append(f"{where}: needs ComfyUI; output pending")
            elif entry.get("code") != fingerprint:
                (errors if entry.get("recorded") == "cpu" else warnings).append(
                    f"{where}: recorded against older code; run: python {TOOL} --check")
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=f"python {TOOL}", description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Run every block and fail on a difference (default)")
    mode.add_argument("--write", action="store_true", help="Run every block and record its output in the page")
    ap.add_argument("--comfy", action="store_true", help="Also run the blocks that need ComfyUI (one GPU job at a "
                    "time: hold the GPU lock)")
    ap.add_argument("--page", action="append", help="Only this page (path relative to docs/manual); repeatable")
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 2), help="Pages run in parallel")
    ap.add_argument("--keep", type=Path, metavar="DIR", help="Copy each session's ~/work to DIR/<page>/<session>/ "
                    "(the media tool takes the manual's images from a --comfy run's files)")
    args = ap.parse_args(argv)
    if args.comfy:
        args.jobs = 1
    pages = manual_pages(args.page)
    if args.page and len(pages) != len(args.page):
        known = {p.relative_to(MANUAL).as_posix() for p in pages}
        print(f"no such page: {', '.join(sorted(set(args.page) - known))}", file=sys.stderr)
        return 2
    started = time.time()
    global KEEP
    KEEP = args.keep.resolve() if args.keep else None
    res = run("write" if args.write else "check", pages, comfy=args.comfy, jobs=args.jobs)
    for w in res.warnings:
        print(f"warning: {w}", file=sys.stderr)
    for e in res.errors:
        print(f"error: {e}", file=sys.stderr)
    print(json.dumps({"ok": not res.errors, "pages": len(pages), **res.counts, "errors": len(res.errors),
                      "seconds": round(time.time() - started, 1)}))
    return 1 if res.errors else 0


if __name__ == "__main__":
    sys.exit(main())
