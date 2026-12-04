"""mode8.humanize: the terminal output of the `mode8` CLI (BC14).

Every command builds one JSON report. Piped (or with ``--json`` / ``MODE8_FORMAT=json``) the CLI
prints that report as the JSON envelope, unchanged: the machine contract never depends on this module.
On a terminal (or with ``--human``) it prints a short summary rendered from the same report
instead: what happened, where the files went, any warning, and up to three next commands with paths
relative to the current directory. Errors go to stderr in at most three lines (message, "did you mean",
next step).

Nothing here changes what a command does; a renderer that cannot read a report falls back to a generic
summary, so a new report key can never break the CLI.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

FORMATS = ("human", "json")
FORMAT_ENV = "MODE8_FORMAT"
# Columns the human output (summaries, --help, the progress line) is laid out for. Set it (with NO_COLOR)
# and the output no longer depends on the terminal: transcripts are byte-stable.
WIDTH_ENV = "MODE8_WIDTH"
MIN_WIDTH, MAX_WIDTH, DEFAULT_WIDTH = 40, 400, 80
DOCS_URL = "https://mode8.dev/manual/"
MAX_NEXT = 3


# ------------------------------------------------------------------------------------------- format

def resolve_format(explicit: str | None = None, stream: Any = None, environ: dict | None = None) -> str:
    """``--json`` / ``--human`` (`explicit`) > ``MODE8_FORMAT`` > ``human`` when `stream` (stdout) is a terminal,
    else ``json``."""
    if explicit in FORMATS:
        return explicit
    env = (environ if environ is not None else os.environ).get(FORMAT_ENV, "").strip().lower()
    if env in FORMATS:
        return env
    return "human" if _isatty(stream if stream is not None else sys.stdout) else "json"


def output_width(stream: Any = None, environ: dict | None = None) -> int:
    """Columns to lay human output out for: ``MODE8_WIDTH`` > the width of `stream` (default stdout) when it
    is a terminal > ``COLUMNS`` > 80, clamped to 40..400."""
    env = os.environ if environ is None else environ
    for key in (WIDTH_ENV,):
        raw = str(env.get(key, "")).strip()
        if raw.isdigit() and int(raw) > 0:
            return max(MIN_WIDTH, min(MAX_WIDTH, int(raw)))
    stream = sys.stdout if stream is None else stream
    if _isatty(stream):
        try:
            cols = os.get_terminal_size(stream.fileno()).columns
            if cols > 0:
                return max(MIN_WIDTH, min(MAX_WIDTH, cols))
        except (AttributeError, OSError, ValueError):
            pass
    raw = str(env.get("COLUMNS", "")).strip()
    if raw.isdigit() and int(raw) > 0:
        return max(MIN_WIDTH, min(MAX_WIDTH, int(raw)))
    return DEFAULT_WIDTH


def _isatty(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


# -------------------------------------------------------------------------------------------- style

class Style:
    """ANSI styling that degrades to plain text (``NO_COLOR``, ``TERM=dumb``, not a terminal) and ASCII
    marks when the stream cannot encode the Unicode ones."""

    def __init__(self, color: bool = False, unicode: bool = True) -> None:
        self.color = color
        self.unicode = unicode
        self.ok = "✓" if unicode else "OK"
        self.fail = "✗" if unicode else "FAIL"
        self.warn = "!"
        self.arrow = "→" if unicode else "->"
        self.dot = "·" if unicode else "-"
        self.block = "█" if unicode else "#"

    def _sgr(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color and text else text

    def bold(self, t: str) -> str:
        return self._sgr("1", t)

    def dim(self, t: str) -> str:
        return self._sgr("2", t)

    def red(self, t: str) -> str:
        return self._sgr("31", t)

    def green(self, t: str) -> str:
        return self._sgr("32", t)

    def yellow(self, t: str) -> str:
        return self._sgr("33", t)

    def cyan(self, t: str) -> str:
        return self._sgr("36", t)

    def swatch(self, hex_color: str, width: int = 2) -> str:
        """A colored block for one ``#rrggbb`` color (truecolor when available, else 256-color)."""
        if not self.color:
            return ""
        m = re.fullmatch(r"#?([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})", str(hex_color))
        if not m:
            return ""
        r, g, b = (int(v, 16) for v in m.groups())
        if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
            code = f"48;2;{r};{g};{b}"
        else:
            code = f"48;5;{16 + 36 * round(r / 51) + 6 * round(g / 51) + round(b / 51)}"
        return f"\x1b[{code}m{' ' * width}\x1b[0m"


def style_for(stream: Any) -> Style:
    """The :class:`Style` for writing to `stream`."""
    env = os.environ
    if env.get("NO_COLOR"):
        color = False
    elif env.get("FORCE_COLOR") or env.get("CLICOLOR_FORCE"):
        color = True
    else:
        color = _isatty(stream) and env.get("TERM", "") != "dumb"
        if color and sys.platform == "win32":  # legacy consoles print raw escapes; modern ones announce themselves
            color = bool(env.get("WT_SESSION") or env.get("TERM") or env.get("ANSICON") or env.get("ConEmuANSI"))
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        "✓✗→·█".encode(enc)
        uni = True
    except (LookupError, UnicodeEncodeError):
        uni = False
    return Style(color=color, unicode=uni)


# ---------------------------------------------------------------------------------------- paths/cmds

class Ctx:
    """Rendering context: the style, the current directory and the parsed command line."""

    def __init__(self, style: Style | None = None, cwd: str | None = None, args: dict | None = None,
                 project: dict | None = None, width: int | None = None) -> None:
        self.style = style or Style()
        self.cwd = os.path.abspath(cwd or os.getcwd())
        self.home = os.path.expanduser("~")
        self.args = args or {}
        self.project = project
        self.width = int(width) if width else output_width()

    def _rel(self, path: str) -> str | None:
        ap = os.path.abspath(path)
        try:
            rel = os.path.relpath(ap, self.cwd)
        except ValueError:  # another drive (Windows)
            return None
        if rel == ".":
            return "."
        if not rel.startswith(".."):
            return rel
        if rel.count("..") <= 2 and len(rel) < len(ap):
            return rel
        return None

    def p(self, path: Any, is_dir: bool = False) -> str:
        """`path` for display: relative to the current directory when inside it, else ``~``-shortened."""
        if path is None or path == "":
            return ""
        text = str(path)
        rel = self._rel(text)
        if rel is None:
            ap = os.path.abspath(text)
            rel = "~" + ap[len(self.home):] if self.home and ap.startswith(self.home + os.sep) else ap
        if is_dir and not rel.endswith(("/", os.sep)):
            rel += "/"
        return rel

    def arg(self, path: Any) -> str:
        """`path` as a command-line token: relative when inside (or near) the current directory, else
        ``~/...`` under the home directory, else absolute."""
        text = str(path)
        rel = self._rel(text)
        if rel is not None:
            return rel
        ap = os.path.abspath(text)
        if self.home and ap.startswith(self.home + os.sep):
            return "~" + ap[len(self.home):]
        return ap

    def cmd(self, *tokens: Any) -> str:
        return " ".join(_quote(str(t)) for t in tokens if t is not None and t != "")

    def relativize(self, command: str) -> str:
        """A shell command with every absolute path token rewritten relative to the current directory."""
        try:
            toks = shlex.split(command)
        except ValueError:
            return command
        return " ".join(_quote(self.arg(t) if os.path.isabs(t) else t) for t in toks)


def _quote(tok: str) -> str:
    """shlex quoting that leaves a ``~/`` prefix unquoted, so the shell still expands it."""
    if tok.startswith("~/") and shlex.quote(tok[2:]) == tok[2:]:
        return tok
    return shlex.quote(tok)


def _stem(path: Any) -> str:
    base = os.path.basename(str(path).rstrip("/\\"))
    return base.rsplit(".", 1)[0] if "." in base else base


def _dir_of(path: Any) -> str:
    return os.path.dirname(str(path)) or "."


_CATEGORY_DIRS = ("frames", "fx", "anim", "sprites", "tiles", "drafts", "shots", "exports")


def _asset_name(path: Any) -> str:
    """A friendly asset name for a file or folder: ``assets/hero/master.png`` and ``assets/hero/frames`` are
    ``hero``; ``frames/hero`` is ``hero``; ``sprites/knight.png`` is ``knight``."""
    p = os.path.abspath(str(path))
    stem = _stem(p)
    if stem in ("master", "frames", "draft", "parts") and os.path.basename(os.path.dirname(p)):
        return os.path.basename(os.path.dirname(p))
    return stem


def _derived_dir(path: Any, kind: str) -> str:
    """Where a natural next step writes `kind` (frames, sprites, exports) for the file `path`:
    ``assets/hero/master.png`` -> ``<root>/<kind>/hero``; ``drafts/hero.png`` -> ``<kind>/hero``."""
    p = os.path.abspath(str(path))
    d = os.path.dirname(p)
    if os.path.basename(os.path.dirname(d)) == "assets":
        base = os.path.dirname(os.path.dirname(d))
    elif os.path.basename(d) in _CATEGORY_DIRS:
        base = os.path.dirname(d)
    else:
        base = d
    return os.path.join(base, kind, _asset_name(p))


def _exports_dir(path: Any) -> str:
    """Where a natural next ``mode8 export`` of `path` (a frame folder) writes: ``<project>/exports/<name>``."""
    p = os.path.abspath(str(path))
    name = _asset_name(p)
    base = os.path.dirname(p)
    if os.path.basename(p) == "frames":  # assets/<name>/frames -> <root>/exports/<name>
        base = os.path.dirname(os.path.dirname(base)) if os.path.basename(os.path.dirname(base)) == "assets" \
            else os.path.dirname(base)
    elif os.path.basename(base) in _CATEGORY_DIRS:  # frames/<name> -> exports/<name>
        base = os.path.dirname(base)
    return os.path.join(base, "exports", name)


def _short(msg: Any, limit: int = 160) -> str:
    """A lint / check message without its pixel-coordinate tail, clipped for one terminal line."""
    text = " ".join(str(msg).split())
    text = re.sub(r":\s*\(\d+,\s*\d+\).*$", "", text)  # "64 semi-transparent pixels: (0,0) (1,0) ..."
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _msg(item: Any) -> str:
    if isinstance(item, dict):
        return _short(item.get("msg") or item.get("message") or item.get("rule") or item)
    return _short(item)


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _size(v: Any) -> str:
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return f"{v[0]}x{v[1]}"
    return ""


def _names(items: Iterable[Any], limit: int = 6) -> str:
    items = [str(i) for i in items]
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f", +{len(items) - limit} more"


# ------------------------------------------------------------------------------------------ summary

@dataclass
class Summary:
    title: str
    status: str = "ok"  # ok | fail | warn | info
    lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    next: list[str] = field(default_factory=list)
    next_title: str = "Next:"


def _wrapped(mark: str, mark_len: int, text: str, width: int) -> list[str]:
    """``  <mark> text`` wrapped to `width` columns, continuation lines indented under the text. Words are
    never broken (a long path stays whole)."""
    import textwrap

    indent = 2 + mark_len + 1
    lines = textwrap.wrap(text, max(20, width - indent), break_long_words=False, break_on_hyphens=False) or [""]
    return [f"  {mark} {lines[0]}"] + [" " * indent + ln for ln in lines[1:]]


_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")


def _visible(text: str) -> int:
    return len(_SGR_RE.sub("", text))


def _fit(line: str, width: int, dot: str) -> list[str]:
    """A summary line of `` · ``-separated facts, broken between facts when it is wider than `width`
    (continuation lines indented two more columns). Other lines are kept whole."""
    sep = f" {dot} "
    if _visible(line) + 2 <= width or sep not in line:
        return [f"  {line}"]
    out: list[str] = []
    cur = ""
    for part in line.split(sep):
        cand = f"{cur}{sep}{part}" if cur else part
        if cur and _visible(cand) + (2 if not out else 4) > width:
            out.append(cur)
            cur = part
        else:
            cur = cand
    out.append(cur)
    return [f"  {out[0]}"] + [f"    {ln}" for ln in out[1:]]


def _pack_facts(text: str, room: int) -> list[str]:
    """`text` in lines of at most `room` columns, broken between `` · ``-separated facts when it has them
    (``·`` or the ASCII ``-``), else between words."""
    import textwrap

    for sep in (" · ", " - "):
        if sep in text:
            break
    else:
        return textwrap.wrap(text, room, break_long_words=False)
    lines: list[str] = []
    cur = ""
    for part in text.split(sep):
        cand = f"{cur}{sep}{part}" if cur else part
        if cur and len(cand) > room:
            lines.append(cur)
            cur = part
        else:
            cur = cand
    lines.append(cur)
    return [w for ln in lines for w in (textwrap.wrap(ln, room, break_long_words=False) if len(ln) > room else [ln])]


def compose(s: Summary, ctx: Ctx) -> str:
    st = ctx.style
    # A run that passed with warnings still gets a check mark; the warnings are flagged below it.
    mark = {"ok": st.green(st.ok), "fail": st.red(st.fail), "warn": st.green(st.ok), "info": ""}[s.status]
    head = f"{mark} {st.bold(s.title)}" if mark else st.bold(s.title)
    out = [head]
    width = getattr(ctx, "width", DEFAULT_WIDTH)
    for line in s.lines:
        if line:
            out += _fit(line, width, st.dot)
    for p in s.problems[:5]:
        out += _wrapped(st.red(st.fail), len(st.fail), str(p), width)
    if len(s.problems) > 5:
        out.append(st.dim(f"    +{len(s.problems) - 5} more (--json for all)"))
    for w in s.warnings[:3]:
        out += _wrapped(st.yellow(st.warn), len(st.warn), _short(w, 320), width)
    if len(s.warnings) > 3:
        out.append(st.dim(f"    +{len(s.warnings) - 3} more warnings (--json for all)"))
    nxt = [n for n in s.next if n][: MAX_NEXT + 1]
    if nxt:
        out.append("")
        out.append(st.dim(s.next_title))
        out += [f"  {n}" for n in nxt]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------- renderers

Renderer = Callable[[dict, Ctx], Summary]
_RENDERERS: dict[str, Renderer] = {}


def renders(*names: str) -> Callable[[Renderer], Renderer]:
    def deco(fn: Renderer) -> Renderer:
        for n in names:
            _RENDERERS[n] = fn
        return fn

    return deco


def _status(report: dict) -> str:
    if report.get("pass") is False:
        return "fail"
    return "warn" if report.get("warnings") else "ok"


def _project_note(ctx: Ctx, report: dict) -> str:
    applied = report.get("project_defaults") or {}
    bits = []
    if applied.get("palette"):
        bits.append(f"palette {applied['palette']}")
    if applied.get("size"):
        bits.append(f"size {_size(applied['size'])}")
    if applied.get("project_root") and "project_root" in applied and not bits:
        bits.append(f"project {ctx.p(applied['project_root'], True)}")
    return ctx.style.dim(f"{', '.join(bits)} from mode8.toml") if bits else ""


_RIG_FOR = (("boss_quadruped", "boss_quadruped"), ("quadruped", "quadruped"), ("humanoid", "humanoid"),
            ("knight", "humanoid"), ("adventurer", "humanoid"), ("topdown", "topdown"), ("mech", "mech"),
            ("flyer", "flyer"), ("starfighter", "vehicle"))


def _archetype_info(archetype: Any) -> dict:
    try:
        from .drafts import ARCHETYPE_INFO  # type: ignore[attr-defined]
    except ImportError:
        return {}
    info = ARCHETYPE_INFO.get(str(archetype)) if isinstance(ARCHETYPE_INFO, dict) else None
    return info if isinstance(info, dict) else {}


def _rig_for(archetype: Any) -> str | None:
    info = _archetype_info(archetype)
    if "rig" in info:
        return info["rig"]
    a = str(archetype or "")
    return next((rig for prefix, rig in _RIG_FOR if a.startswith(prefix)), None)


def _subject(archetype: str) -> str:
    """A starter prompt for an archetype: ``knight_right`` -> ``armored knight with plumed helm, ..., side view,
    facing right`` (the archetype's own description when it has one)."""
    info = _archetype_info(archetype)
    if info.get("subject"):
        bits = [str(info["subject"]).split(",")[0]]  # the first clause keeps the suggested command short
        if info.get("view"):
            bits.append(f"{info['view']} view" if "view" not in str(info["view"]) else str(info["view"]))
        if info.get("facing") in ("left", "right"):
            bits.append(f"facing {info['facing']}")
        return ", ".join(bits)
    words = " ".join(w for w in str(archetype).split("_") if w not in ("left", "right"))
    facing = "facing left" if str(archetype).endswith("_left") else "facing right" if str(archetype).endswith(
        "_right") else ""
    return ", ".join([words, "side view", facing] if facing else [words])


# Plain words for lint / gate rule names (the same wording Studio's Checks tab uses).
RULE_WORDS = {
    "grid": "pixels are uneven (upscaled art)",
    "fidelity": "lost the look of the render",
    "palette_fit": "the palette can't hold these colors",
    "orphan_ratio": "looks noisy (isolated pixels)",
    "dither": "dither pattern where none was asked",
    "color_budget": "too many or too-similar colors",
    "key_residue": "background left inside the sprite",
    "frame_border": "has a frame or kept background",
    "double_outline": "outline drawn twice",
    "subject_fill": "subject doesn't fill the canvas",
    "ground_shadow": "baked ground shadow under the feet",
    "pose_match": "pose drifted from the draft",
    "facing": "faces the wrong way",
    "tile_seam": "visible seam when tiled",
    "tile_lattice": "a sheet of small tiles, not one tile",
    # round 2 gate rules (T1)
    "detail_loss": "too much detail was squeezed out",
    "sharpness": "soft or smeared compared to the render",
    "value_structure": "flat or crushed shading",
    "bg_shape": "kept a backdrop shape behind the subject",
}


def _rule_msg(e: Any) -> str:
    """A lint error with its rule in plain words: ``key residue: background left inside the sprite (...)``."""
    if isinstance(e, dict) and e.get("rule") in RULE_WORDS:
        return f"{RULE_WORDS[e['rule']]}: {_msg(e)}"
    return _msg(e)


def _grid_line(r: dict, ctx: Ctx) -> str:
    """``art 64x72 px on a 5 px grid, reduced 1.4x`` from the grid-aware pixelizer's report keys."""
    native = r.get("native_size")
    if not native:
        return ""
    block = r.get("block")
    fit = r.get("grid_fit")
    red = r.get("reduction")
    grid = f" on a {block:g} px grid" if isinstance(block, (int, float)) and block > 1 else " (no pixel grid found)"
    text = f"art {_size(native)} px{grid}"
    if fit == "reduced" and isinstance(red, (int, float)):
        text += f", reduced {red:g}x"
    elif fit == "native":
        text += ", kept 1:1"
    elif fit == "padded":
        text += ", padded (coarser than the target)"
    elif fit == "stretched":
        text += ", stretched unevenly"
    return text


def _palette_fit_text(fit: Any, palette: Any) -> str:
    if not isinstance(fit, (int, float)):
        return ""
    if not fit and not palette:
        return "auto palette"
    word = "good" if fit < 0.03 else "fair" if fit < 0.06 else "poor"
    return f"palette fit {fit:.3f} ({word})"


def _outline_text(r: dict) -> str:
    mode = r.get("outline")
    if r.get("outline_added"):
        return "outline added" + (" (black)" if mode == "black" else " (darkest color)")
    if mode == "none":
        return "no outline added"
    return ""


@renders("init")
def _r_init(r: dict, ctx: Ctx) -> Summary:
    if "templates" in r:  # init --list-templates
        return _r_templates(r, ctx)
    if "refreshed" in r:  # init --refresh-godot
        return _r_refresh_godot(r, ctx)
    if "template" in r:
        return _r_init_template(r, ctx)
    root = r.get("project_root", ".")
    cfg = r.get("config") or {}
    cd = ctx.arg(root)
    created = bool(r.get("created"))
    title = f"Created project {ctx.p(root, True)}" if created else f"{ctx.p(root, True)} is already a project"
    s = Summary(title, status="ok" if created else "info")
    bits = [f"palette {cfg.get('default_palette')}" if cfg.get("default_palette") else "",
            f"new assets {_size(cfg.get('default_size'))}" if cfg.get("default_size") else "",
            f"ComfyUI {cfg.get('comfy_url')}" if cfg.get("comfy_url") else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in bits if b))
    if not created:
        s.lines.append(ctx.style.dim("nothing changed; edit mode8.toml to change its settings"))
    s.next = ([f"cd {shlex.quote(cd)}"] if cd != "." else []) + [
        "mode8 draft knight_right --out drafts/hero.png",
        "mode8 studio .",
        "mode8 doctor" + ctx.style.dim("   # check the local AI setup for mode8 gen"),
    ]
    return s


_LABELS = {"ui_kit": "UI kit", "font": "font"}


def _r_init_template(r: dict, ctx: Ctx) -> Summary:
    root = r.get("project_root", ".")
    assets = list(r.get("assets") or [])
    lint = r.get("lint") or {}
    ok = r.get("pass") is not False
    s = Summary(f"Created the {r.get('template')} starter in {ctx.p(root, True)}", status="ok" if ok else "fail")
    checked = lint.get("checked", len(assets))
    failed = lint.get("failed") or []
    lint_txt = (f"lint {checked - len(failed)}/{checked} passed" if checked else "")
    s.lines.append(f" {ctx.style.dot} ".join(b for b in (_plural(len(assets), "asset"),
                                                          f"palette {r.get('palette')}", lint_txt) if b))
    sprites = [a for a in assets if not str(a).startswith("ui_")]
    ui = [a for a in assets if str(a).startswith("ui_")]
    if sprites:
        s.lines.append(_names(sprites, 10) + (f" + {_plural(len(ui), 'UI piece')}" if ui else ""))
    outs = r.get("outputs") or {}
    parts = [f"{_LABELS.get(k, k.replace('_', ' '))} {ctx.style.arrow} {ctx.p(os.path.join(root, v['dir']), True)}"
             for k, v in outs.items() if isinstance(v, dict) and v.get("dir")]
    if parts:
        s.lines.append(f" {ctx.style.dot} ".join(parts))
    godot = r.get("godot") if isinstance(r.get("godot"), dict) else {}
    if godot.get("dir"):
        main = os.path.basename(str(godot.get("main_scene") or "")) or "project.godot"
        s.lines.append(f"Godot project {ctx.style.arrow} {ctx.p(os.path.join(root, godot['dir']), True)} "
                       f"(runs {main})")
    if r.get("skipped"):
        s.lines.append(ctx.style.dim(f"kept {_plural(len(r['skipped']), 'existing file')} (--force overwrites)"))
    for f in failed[:3]:
        s.problems.append(_msg(f) if not isinstance(f, str) else f"lint failed: {f}")
    s.warnings = [str(w) for w in r.get("warnings") or []]
    cd = ctx.arg(root)
    lead = sprites[0] if sprites else "hero"
    if r.get("next"):  # the starter's own next steps (cd, run the Godot project, open Studio, ...)
        s.next = [ctx.relativize(c) for c in r["next"] if isinstance(c, str)]
        return s
    s.next = [f"cd {shlex.quote(cd)}"] if cd != "." else []
    s.next.append("mode8 studio .")
    frames_dir = os.path.join(root, "assets", lead, "frames")
    has_frames = os.path.isdir(frames_dir)
    exp = ["mode8", "export", f"assets/{lead}/frames" if has_frames else f"assets/{lead}/master.png",
           "--out-dir", f"exports/{lead}", "--name", lead]
    if has_frames:
        exp += ["--animations", f"assets/{lead}/master.m8.json"]
    s.next.append(shlex.join(exp))
    s.next.append(f"mode8 lint assets/{lead}/master.png --quality")
    return s


def _r_refresh_godot(r: dict, ctx: Ctx) -> Summary:
    rows = [x for x in r.get("refreshed") or [] if isinstance(x, dict)]
    props = list(r.get("props") or [])
    s = Summary(f"Refreshed {_plural(len(rows) + len(props), 'asset')} in {ctx.p(r.get('godot') or 'godot', True)}")
    if rows:
        s.lines.append(", ".join(f"{x.get('asset')} ({x.get('kind')})" if x.get("kind") else str(x.get("asset"))
                                 for x in rows[:10]) + (f" +{len(rows) - 10} more" if len(rows) > 10 else ""))
    if props:
        s.lines.append(f"props {_names(props, 10)}")
    if r.get("skipped"):
        s.lines.append(ctx.style.dim(f"no Godot export yet, left alone: {_names(r['skipped'], 8)}"))
    s.lines.append(ctx.style.dim("project.godot, main.tscn, player.gd, tiles, UI kit and font were not touched"))
    s.next = ["godot -e --path godot"]
    return s


def _r_templates(r: dict, ctx: Ctx) -> Summary:
    details = r.get("details") or [{"template": t} for t in r.get("templates") or []]
    s = Summary(f"{_plural(len(details), 'starter template')}", status="info")
    width = max((len(str(d.get("template", ""))) for d in details), default=8)
    for d in details:
        desc = str(d.get("description") or "").split(": ")[0].rstrip(".")
        bits = [desc, _plural(len(d.get("assets") or []), "asset") if d.get("assets") else "",
                str(d.get("palette") or "")]
        s.lines.append(f"{ctx.style.bold(str(d.get('template', '')).ljust(width))}  "
                       + f" {ctx.style.dot} ".join(b for b in bits if b))
    first = (r.get("templates") or ["platformer"])[0]
    s.next = [f"mode8 init my-game --template {first}"]
    return s


@renders("draft")
def _r_draft(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out", "")
    arch = r.get("archetype", "")
    if r.get("source") and not arch:  # draft --source IMAGE
        s = Summary(f"Drafted {ctx.p(out)} ({_size(r.get('size'))}, "
                    f"{_plural(int(r.get('colors_used') or 0), 'color')}) from {ctx.p(r['source'])}")
        bits = [f"background {r['background']} keyed" if r.get("background") else "kept the image's transparency",
                f"reduced {1 / r['scale']:.1f}x" if isinstance(r.get("scale"), (int, float)) and 0 < r["scale"] < 1
                else "",
                f"baked shadow removed ({r['shadow_px']} px)" if r.get("shadow_px") else ""]
        s.lines.append(f" {ctx.style.dot} ".join(b for b in bits if b))
        s.lines.append(_project_note(ctx, r))
        s.next.append(ctx.cmd("mode8", "gen", "SUBJECT", "--draft", ctx.arg(out), "--out",
                              ctx.arg(_derived_dir(out, "sprites") + ".png")) + ctx.style.dim("   # needs ComfyUI"))
        s.next.append(ctx.cmd("mode8", "studio", "."))
        return s
    pose = f", pose {r['pose']}" if r.get("pose") and r.get("pose") != "idle" else ""
    s = Summary(f"Drafted {arch} ({_size(r.get('size'))}{pose}) {ctx.style.arrow} {ctx.p(out)}")
    s.lines.append(_project_note(ctx, r))
    sprite = _derived_dir(out, "sprites") + ".png"
    s.next.append(ctx.cmd("mode8", "gen", _subject(arch) or "pixel-art sprite", "--draft", ctx.arg(out),
                          "--out", ctx.arg(sprite)) + ctx.style.dim("   # needs ComfyUI"))
    rig = _rig_for(arch)
    if rig:
        s.next.append(ctx.cmd("mode8", "anim", ctx.arg(out), "--rig", rig, "--out-dir",
                              ctx.arg(_derived_dir(out, "frames"))))
    s.next.append(ctx.cmd("mode8", "studio", "."))
    return s


def _gen_like(r: dict, ctx: Ctx, verb: str) -> Summary:
    out = r.get("out", "")
    cands = r.get("candidates") or []
    ok = r.get("pass") is not False
    size = _size(r.get("size"))
    asked = _size(r.get("requested_size")) if r.get("requested_size") else ""
    if asked and asked != size:  # a scene kept on its own grid (T1-4): say so
        size = f"{size}, asked for {asked}"
    title = f"{verb} {ctx.p(out)} ({size})" if ok else f"{verb} {ctx.p(out)}, but it fails lint"
    s = Summary(title, status=_status(r))
    bits = []
    if cands:
        passing = sum(1 for c in cands if c.get("pass"))
        idx = r.get("chosen_index")
        bits.append(f"best of {_plural(len(cands), 'candidate')}" + (f" (#{idx})" if idx is not None else "")
                    + f", {passing} passed")
    if r.get("score") is not None:
        bits.append(f"score {r['score']}")
    if r.get("colors_used"):
        bits.append(_plural(int(r["colors_used"]), "color"))
    if r.get("preset"):
        bits.append(f"preset {r['preset']}")
    if isinstance(r.get("passes"), int) and r["passes"] > 1:
        bits.append(f"{r['passes']} passes")
    s.lines.append(f" {ctx.style.dot} ".join(bits))
    s.lines.append(_grid_line(r, ctx))
    looks = [_palette_fit_text(r.get("palette_fit"), r.get("palette")),
             f"pose match {r['pose_match']:.2f}" if isinstance(r.get("pose_match"), (int, float)) else "",
             f"fidelity {r['fidelity']:.2f}" if isinstance(r.get("fidelity"), (int, float)) else "",
             _outline_text(r)]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in looks if b))
    if r.get("sheet"):
        s.lines.append(f"review sheet {ctx.style.arrow} {ctx.p(r['sheet'])}")
    if r.get("keep_candidates"):
        s.lines.append(f"candidates {ctx.style.arrow} {ctx.p(r['keep_candidates'], True)}")
    s.lines.append(_project_note(ctx, r))
    for e in (r.get("lint_errors") or [])[:3]:
        s.problems.append(_rule_msg(e))
    for f in r.get("failed_candidates") or []:
        fail = f.get("failure") or {}
        s.warnings.append(f"candidate {f.get('index')} failed: {fail.get('msg', '')}")
    rejected = [c for c in cands if c.get("failed_rules") and not c.get("pass")]
    if rejected and ok:
        s.lines.append(ctx.style.dim("rejected: " + "; ".join(
            f"#{c.get('index')} {', '.join(RULE_WORDS.get(x, x) for x in c['failed_rules'][:2])}"
            for c in rejected[:3])))
    s.warnings += [str(w) for w in r.get("warnings") or []]
    if ok:
        rig = "humanoid"
        s.next.append(ctx.cmd("mode8", "anim", ctx.arg(out), "--rig", rig, "--out-dir",
                              ctx.arg(_derived_dir(out, "frames"))))
        s.next.append(ctx.cmd("mode8", "lint", ctx.arg(out), "--quality"))
    else:
        s.next.append(ctx.cmd("mode8", "lint", ctx.arg(out), "--fix") + ctx.style.dim("   # repair alpha / palette"))
        s.next.append(ctx.style.dim("re-run with another --seed or more candidates (--n 6)"))
    return s


@renders("gen")
def _r_gen(r: dict, ctx: Ctx) -> Summary:
    return _gen_like(r, ctx, "Generated")


@renders("inpaint")
def _r_inpaint(r: dict, ctx: Ctx) -> Summary:
    return _gen_like(r, ctx, "Inpainted")


@renders("studio")
def _r_studio(r: dict, ctx: Ctx) -> Summary:
    s = Summary(f"Mode 8 Studio is running: {r.get('url', '')}")
    s.lines.append(f"project {ctx.p(r.get('project_root', '.'), True)}"
                   + (" (new: mode8.toml created)" if r.get("project_initialized") else "")
                   + (f" {ctx.style.dot} ComfyUI {r['comfy_url']}" if r.get("comfy_url") else ""))
    if r.get("lan_url"):
        s.lines.append(f"on your network: {r['lan_url']}")
    s.lines.append(ctx.style.dim("the link carries the session token; Ctrl-C stops the Studio"))
    return s


@renders("icons")
def _r_icons(r: dict, ctx: Ctx) -> Summary:
    icons = r.get("icons") or []
    passed = sum(1 for i in icons if i.get("pass"))
    out_dir = _dir_of(icons[0]["out"]) if icons and icons[0].get("out") else ctx.args.get("out_dir", ".")
    size = _size(icons[0].get("size")) if icons else ""
    s = Summary(f"Icon set: {passed}/{_plural(len(icons), 'icon')} passed ({size}) {ctx.style.arrow} "
                f"{ctx.p(out_dir, True)}", status=_status(r))
    for ic in icons:
        why = "passes checks" if ic.get("pass") else ", ".join(
            RULE_WORDS.get(x, x.replace("_", " ")) for x in (ic.get("failed_rules") or [])[:2]) or "fails checks"
        s.lines.append(f"{ctx.p(ic.get('out', ''))}  {ctx.style.dim(why)}")
    if r.get("sheet"):
        s.lines.append(f"review sheet {ctx.style.arrow} {ctx.p(r['sheet'])}")
    s.lines.append(_project_note(ctx, r))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    if r.get("pass") is False:
        s.next.append(ctx.style.dim("re-run with another --seed or more candidates (--n 4)"))
    return s


@renders("cast")
def _r_cast(r: dict, ctx: Ctx) -> Summary:
    jobs = r.get("jobs") or r.get("members") or []
    if r.get("dry_run"):
        s = Summary(f"Cast plan: {_plural(len(jobs), 'member')} (dry run, nothing rendered)", status="info")
        for j in jobs[:8]:
            s.lines.append(f"{ctx.style.bold(str(j.get('name')))}  {_short(j.get('prompt', ''), 60)}  "
                           f"{ctx.style.dim(str(j.get('archetype') or ''))}")
        if len(jobs) > 8:
            s.lines.append(ctx.style.dim(f"+{len(jobs) - 8} more"))
        argv = ctx.args
        s.next = [ctx.cmd("mode8", "cast", ctx.arg(argv.get("manifest", "cast.json")), "--out-dir",
                          ctx.arg(argv.get("out_dir", r.get("out_dir", "cast"))))]
        return s
    passed = sum(1 for j in jobs if j.get("pass"))
    s = Summary(f"Cast: {passed}/{len(jobs)} members passed {ctx.style.arrow} {ctx.p(r.get('out_dir', ''), True)}",
                status=_status(r))
    for j in jobs:
        if not j.get("pass"):
            s.problems.append(f"{j.get('name')}: {_msg((j.get('failure') or {}).get('msg') or 'failed lint')}")
    s.warnings = [str(w) for w in r.get("warnings") or []]
    return s


@renders("parts")
def _r_parts(r: dict, ctx: Ctx) -> Summary:
    out = r.get("parts_map", "")
    s = Summary(f"Part map {ctx.style.arrow} {ctx.p(out)} ({_plural(len(r.get('part_ids') or []), 'part')})")
    if r.get("overlay"):
        s.lines.append(f"overlay preview {ctx.style.arrow} {ctx.p(r['overlay'])}")
    image = ctx.args.get("image")
    if image:
        s.next.append(ctx.cmd("mode8", "anim", ctx.arg(image), "--parts", ctx.arg(out), "--rig",
                              ctx.args.get("rig") or "humanoid", "--out-dir",
                              ctx.arg(_derived_dir(image, "frames"))))
    return s


@renders("anim")
def _r_anim(r: dict, ctx: Ctx) -> Summary:
    frames = r.get("frames") or []
    anims = r.get("animations") or {}
    out_dir = _dir_of(frames[0]) if frames else ctx.args.get("out_dir", ".")
    s = Summary(f"Animated {_plural(len(frames), 'frame')} {ctx.style.arrow} {ctx.p(out_dir, True)}")
    if anims:
        s.lines.append(", ".join(f"{name} {len((a or {}).get('frames') or [])}" for name, a in anims.items())
                       + (f"  {ctx.style.dim('rig ' + str(r.get('rig')))}" if r.get("rig") else ""))
    if r.get("sheet"):
        s.lines.append(f"strip {ctx.style.arrow} {ctx.p(r['sheet'])}")
    master = r.get("master") or ""
    name = _asset_name(master) if master else _asset_name(out_dir)
    exp = os.path.join(os.path.dirname(_exports_dir(out_dir)), name)
    s.next = [ctx.cmd("mode8", "export", ctx.arg(out_dir), "--out-dir", ctx.arg(exp), "--name", name),
              ctx.cmd("mode8", "verify", "--assets-dir", ctx.arg(out_dir), "--check-anim", "--include-root")]
    return s


@renders("tile")
def _r_tile(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out", "")
    frames = int(r.get("frames") or 1)
    anim = f", {_plural(frames, 'frame')}" if r.get("animated") and frames > 1 else ""
    nvar = int(r.get("variants") or 1)
    var = f", {nvar} variants" if nvar > 1 else (f", variant {r['variant']}" if r.get("variant") else "")
    s = Summary(f"Tile {r.get('kind')} ({_size(r.get('size'))}{anim}{var}) {ctx.style.arrow} {ctx.p(out)}")
    files = [f for f in r.get("files") or [] if f != out]
    if files:
        s.lines.append(f"also {_names(ctx.p(f) for f in files)}")
    axes = {"xy": "tiles seamlessly in every direction", "x": "tiles seamlessly left/right",
            "y": "tiles seamlessly up/down"}.get(str(r.get("seamless") or ""))
    view = {"top": "top-down", "side": "side view", "prop": "prop"}.get(str(r.get("view") or ""))
    if axes or view:
        s.lines.append(f" {ctx.style.dot} ".join(b for b in (view, axes) if b)
                       + (" (and with each other)" if axes and nvar > 1 else ""))
    s.lines.append(_project_note(ctx, r))
    kind = str(r.get("kind", ""))
    if kind in ("brick", "grass", "dirt", "water", "cobble", "scifi_panel", "platform", "iso_tile", "ground_top",
                "ground_fill") or kind.endswith(("_side", "_top")):
        s.next.append(ctx.cmd("mode8", "autotile", ctx.arg(out), "--out-dir",
                              ctx.arg(os.path.join(_dir_of(os.path.abspath(out)), f"{_stem(out)}_set"))))
    s.next.append(ctx.cmd("mode8", "lint", ctx.arg(out), "--quality"))
    return s


@renders("autotile")
def _r_autotile(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    s = Summary(f"Autotile {r.get('name')}: {r.get('tile_count')} {r.get('layout')} tiles "
                f"({_size(r.get('tile_size'))}) {ctx.style.arrow} {ctx.p(out, True)}", status=_status(r))
    sheet = (r.get("sheet") or {}).get("image")
    if sheet:
        s.lines.append(f"sheet {ctx.p(sheet)}")
    look = [{"top": "top-down", "side": "side view (lip on top)"}.get(str(r.get("view") or ""), ""),
            f"{r['style']} edges" if r.get("style") else "",
            _plural(int(r["interior_variants"]), "interior variant") if r.get("interior_variants") else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in look if b))
    eng = []
    godot = r.get("godot") or {}
    if godot.get("tres"):
        layers = [x for x, on in (("physics", godot.get("physics")), ("occluders", godot.get("occluders"))) if on]
        eng.append(f"Godot TileSet {ctx.p(godot['tres'])}" + (f" ({' + '.join(layers)})" if layers else ""))
    if (r.get("tiled") or {}).get("tsx"):
        eng.append(f"Tiled {ctx.p(r['tiled']['tsx'])}")
    if eng:
        s.lines.append(f" {ctx.style.dot} ".join(eng))
    s.lines.append(_project_note(ctx, r))
    for key in ("seam_lint", "sheet_lint"):
        for e in ((r.get(key) or {}).get("errors") or [])[:2]:
            s.problems.append(f"{key.replace('_', ' ')}: {_msg(e)}")
    s.warnings = [str(w) for w in r.get("warnings") or []]
    return s


@renders("lint")
def _r_lint(r: dict, ctx: Ctx) -> Summary:
    f = r.get("file", "")
    ok = r.get("pass") is not False
    m = r.get("metrics") or {}
    q = r.get("quality")
    strict_fail = ok and bool(ctx.args.get("quality_strict")) and q is not None and not q.get("pass", True)
    status = "fail" if (not ok or strict_fail) else ("warn" if r.get("warnings") or (q and q.get("issues")) else "ok")
    s = Summary(f"{ctx.p(f)} {'passes' if ok else 'fails'} lint" + (" (quality warnings fail --quality-strict)"
                                                                     if strict_fail else ""), status=status)
    bits = [_size(r.get("size")), _plural(int(m.get("colors", 0)), "color") if "colors" in m else ""]
    if isinstance(m.get("pose_match"), (int, float)):
        gate = ctx.args.get("min_pose_match")
        bits.append(f"pose match {m['pose_match']:.2f}" + (f" (min {gate:g})" if isinstance(gate, (int, float))
                                                            else " (advisory)"))
    if m.get("art_type"):
        bits.append(f"{m['art_type']} quality bar")
    if q is not None and isinstance(q.get("score"), (int, float)):
        bits.append(f"quality {q['score']:.1f}/10")
    s.lines.append(f" {ctx.style.dot} ".join(b for b in bits if b))
    fixed = r.get("fixed")
    if isinstance(fixed, dict):
        done = [k.replace("_", " ") for k, v in fixed.items() if v and not isinstance(v, (dict, list))]
        if done:
            s.lines.append(f"fixed: {', '.join(done)}")
    s.lines.append(_project_note(ctx, r))
    s.problems = [_rule_msg(e) for e in r.get("errors") or []]
    s.warnings = [_msg(w) for w in r.get("warnings") or []]
    if q:
        s.warnings += [f"{i.get('rule')}: {_msg(i)}" for i in q.get("issues") or []]
    if not ok:
        fixed_out = os.path.join(_dir_of(f), f"{_stem(f)}_fixed.png")
        # --fix snaps to the palette the run was checked against: repeat an explicit --palette
        pal = ["--palette", ctx.arg(ctx.args["palette"])] if ctx.args.get("palette") else []
        s.next.append(ctx.cmd("mode8", "lint", ctx.arg(f), *pal, "--fix", "--out", ctx.arg(fixed_out))
                      + ctx.style.dim("   # repair alpha, islands, palette"))
    elif q is None:
        s.next.append(ctx.cmd("mode8", "lint", ctx.arg(f), "--quality")
                      + ctx.style.dim("   # also check noise, jaggies, ramps"))
    return s


@renders("pixelize")
def _r_pixelize(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out", "")
    s = Summary(f"Pixelized {ctx.style.arrow} {ctx.p(out)} ({_size(r.get('size'))}, "
                f"{_plural(int(r.get('colors_used') or 0), 'color')})", status=_status(r))
    s.lines.append(_grid_line(r, ctx))
    bits = [_palette_fit_text(r.get("palette_fit"), r.get("palette")),
            f"background {r['bg_color']} keyed" if r.get("transparent") and r.get("bg_color") else "",
            f"dither {r['dither']}" if r.get("dither") not in (None, "none") else "",
            f"metric {r['metric']}" if r.get("metric") and r.get("palette") else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in bits if b))
    if r.get("preview"):
        s.lines.append(f"preview {ctx.style.arrow} {ctx.p(r['preview'])}")
    s.lines.append(_project_note(ctx, r))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    s.next = [ctx.cmd("mode8", "lint", ctx.arg(out), "--quality")]
    return s


@renders("export")
def _r_export(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    fmts = r.get("formats") or []
    s = Summary(f"Exported {r.get('name')} ({_plural(int(r.get('frame_count') or 0), 'frame')}) {ctx.style.arrow} "
                f"{ctx.p(out, True)}", status=_status(r))
    s.lines.append(f"{', '.join(fmts)} {ctx.style.dot} {_plural(len(r.get('files') or []), 'file')}")
    anims = r.get("animations") or {}
    if anims:
        s.lines.append("animations " + ", ".join(anims))
    gif = r.get("gif") or {}
    tres = (r.get("godot") or {}).get("tres")
    gif_anims = gif.get("animations") or {}
    gif_txt = (f"preview {ctx.p(gif['path'])}" + (f" + one GIF per animation ({len(gif_anims)})"
                                                   if len(gif_anims) > 1 else "")) if gif.get("path") else ""
    looks = [gif_txt, f"Godot {ctx.p(tres)}" if tres else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in looks if b))
    scene = r.get("godot_scene") or {}
    if scene.get("tscn"):
        kind = {"character": "CharacterBody2D", "static": "StaticBody2D", "sprite": "Sprite only"}.get(
            str(scene.get("kind") or ""), str(scene.get("kind") or ""))
        s.lines.append(f"scene {ctx.p(scene['tscn'])}" + (f" ({kind}" + (", mode8_actor.gd" if scene.get(
            "actor_script") else "") + ")" if kind else ""))
    maps = r.get("maps") or {}
    if maps.get("lit_frames"):
        s.lines.append(f"lit SpriteFrames {ctx.p(maps['lit_frames'])}"
                       + (f" {ctx.style.dot} relief {maps['relief']:g}" if isinstance(maps.get("relief"), (int, float))
                          else ""))
    s.lines.append(_project_note(ctx, r))
    if r.get("skipped"):
        s.warnings.append(f"skipped: {_names(r['skipped'])}")
    s.warnings += [str(w) for w in r.get("warnings") or []]
    s.next = [ctx.cmd("mode8", "verify", "--assets-dir", ctx.arg(out))]
    return s


@renders("ui")
def _r_ui(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    pieces = r.get("pieces") or {}
    style = f" ({r['style']})" if r.get("style") else ""
    s = Summary(f"UI kit{style}: {_plural(len(pieces), 'piece')} {ctx.style.arrow} {ctx.p(out, True)}",
                status=_status(r))
    s.lines.append(_names(pieces, 6))
    godot = r.get("godot") or {}
    theme = godot.get("theme")
    font = godot.get("font") if isinstance(godot.get("font"), dict) else None
    scenes = godot.get("scenes") if isinstance(godot.get("scenes"), dict) else {}
    if theme:
        extras = []
        if font:
            extras.append(f"font size {font.get('size')}" + (", a white tint mask" if font.get("tinted") else ""))
        if scenes:
            extras.append(", ".join(k.replace("_", " ") for k in scenes) + " scene")
        s.lines.append(f"Godot theme {ctx.p(theme)}" + (f" ({'; '.join(extras)})" if extras else ""))
    pv = r.get("preview") if isinstance(r.get("preview"), dict) else None
    if pv:
        labels = [lb for lb in pv.get("labels") or [] if isinstance(lb, dict)]
        low = [lb for lb in labels if lb.get("enabled", True) and isinstance(lb.get("contrast"), (int, float))
               and lb["contrast"] < 4.5]
        worst = min((lb["contrast"] for lb in labels if isinstance(lb.get("contrast"), (int, float))
                     and lb.get("enabled", True)), default=None)
        fact = (f"{_plural(len(labels), 'label')}, contrast {worst:.1f}:1 or more" if worst is not None and not low
                else f"{_plural(len(low), 'label')} under 4.5:1" if low else "")
        path = pv.get("path") or pv.get("out") or ctx.args.get("preview")
        s.lines.append(f"preview {ctx.style.arrow} {ctx.p(path)}" + (f" ({fact})" if fact else "") if path else fact)
    s.lines.append(_project_note(ctx, r))
    for f in (r.get("lint") or {}).get("failed") or []:
        s.problems.append(_msg(f))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    # a --source re-export reuses the kit's theme (its font is already wired in): only verify
    s.next = [] if font or r.get("source") else [ctx.cmd("mode8", "font", "--out-dir", ctx.arg(out))]
    s.next.append(ctx.cmd("mode8", "verify", "--assets-dir", ctx.arg(out)))
    return s


@renders("font")
def _r_font(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    name = f" {r['name']}" if r.get("name") and r.get("name") != "font" else ""
    s = Summary(f"Bitmap font{name}: {_plural(int(r.get('glyph_count') or 0), 'glyph')}, "
                f"line height {r.get('line_height')} {ctx.style.arrow} {ctx.p(out, True)}")
    s.lines.append(f" {ctx.style.dot} ".join(ctx.p(r[k]) for k in ("fnt", "png") if r.get(k)))
    bits = ["monospaced" if r.get("mono") else "proportional",
            {"latin1": "Latin-1", "ascii": "ASCII"}.get(str(r.get("charset") or ""), str(r.get("charset") or "")),
            f"{r['kerning_pairs']} kerning pairs" if r.get("kerning_pairs") else "",
            f"Godot font size {r['size']} draws it 1:1" if r.get("size") else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in bits if b))
    return s


@renders("fx")
def _r_fx(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    kinds = r.get("kinds") or list((r.get("effects") or {}).keys())
    s = Summary(f"FX {_names(kinds, 4)}: {_plural(len(r.get('files') or []), 'frame')} {ctx.style.arrow} "
                f"{ctx.p(out, True)}")
    if r.get("sheet"):
        s.lines.append(f"sheet {ctx.p(r['sheet'])}")
    if r.get("timing_sidecar"):
        s.lines.append(f"timing {ctx.style.arrow} {ctx.p(r['timing_sidecar'])} (export keeps the per-frame durations)")
    s.lines.append(_project_note(ctx, r))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    s.next = [ctx.cmd("mode8", "export", ctx.arg(out), "--out-dir", ctx.arg(_exports_dir(out)),
                      "--name", _asset_name(out), "--formats", "atlas,gif")]
    return s


@renders("import")
def _r_import(r: dict, ctx: Ctx) -> Summary:
    root = r.get("project_root", ".")
    name = r.get("asset", "")
    s = Summary(f"Imported {name}: {_plural(int(r.get('frame_count') or 0), 'frame')} "
                f"({_size(r.get('size'))}) {ctx.style.arrow} {ctx.p(os.path.join(root, 'assets', name), True)}",
                status=_status(r))
    bits = [f"palette {r['palette']}" + (" (new)" if r.get("palette_created") else "") if r.get("palette") else "",
            "animations " + ", ".join(r["animations"]) if r.get("animations") else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in bits if b))
    if r.get("project_initialized"):
        s.lines.append(f"initialized a new project in {ctx.p(root, True)}")
    s.warnings = [str(w) for w in r.get("warnings") or []]
    asset = os.path.join(root, "assets", name)
    s.next = [ctx.cmd("mode8", "studio", ctx.arg(root)),
              ctx.cmd("mode8", "export", ctx.arg(os.path.join(asset, "frames")), "--out-dir",
                      ctx.arg(os.path.join(root, "exports", name)), "--name", name, "--animations",
                      ctx.arg(os.path.join(asset, "master.m8.json")))]
    return s


@renders("maps")
def _r_maps(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    s = Summary(f"Lighting maps for {_plural(int(r.get('count') or 0), 'sprite')} {ctx.style.arrow} "
                f"{ctx.p(out, True)}", status=_status(r))
    cov = r.get("emissive_coverage")
    s.lines.append(f"{_plural(len(r.get('normal_files') or []), 'normal map')}, "
                   f"{_plural(len(r.get('emission_files') or []), 'emission map')}"
                   + (f" {ctx.style.dot} glow covers {cov:.1%}" if isinstance(cov, (int, float)) else ""))
    shape = [f"bevel {r['bevel']:g} px" if isinstance(r.get("bevel"), (int, float)) else "",
             f"relief {r['relief']:g}" if isinstance(r.get("relief"), (int, float)) else ""]
    s.lines.append(f" {ctx.style.dot} ".join(b for b in shape if b))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    return s


@renders("recolor")
def _r_recolor(r: dict, ctx: Ctx) -> Summary:
    shader = r.get("shader") or {}
    out = r.get("out_dir") or shader.get("out_dir") or ctx.args.get("out_dir") or ""
    n = int(r.get("count") or len(r.get("files") or []))
    variants = list(shader.get("variants") or [])
    title = (f"Recolored {_plural(n, 'sprite')} {ctx.style.arrow} {ctx.p(out, True)}" if n
             else f"Palette shader ({_plural(len(variants), 'variant')}) {ctx.style.arrow} {ctx.p(out, True)}")
    s = Summary(title, status=_status(r))
    if r.get("mapping"):
        s.lines.append(f"{_plural(len(r['mapping']), 'color')} mapped"
                       + (f" to {_stem(r['target_palette'])}" if r.get("target_palette") else ""))
    if shader:
        s.lines.append(f"Godot shader {ctx.p(shader.get('shader') or shader.get('out_dir') or '')}"
                       + (f" {ctx.style.dot} material {ctx.p(shader['material'])}" if shader.get("material") else "")
                       + (f" {ctx.style.dot} variants {', '.join(str(v) for v in variants)}" if variants else ""))
    if r.get("unmapped_colors"):
        s.warnings.append(f"{_plural(len(r['unmapped_colors']), 'color')} had no mapping and were kept")
    s.warnings += [str(w) for w in r.get("warnings") or []]
    if n:
        s.next = [ctx.cmd("mode8", "export", ctx.arg(out), "--out-dir", ctx.arg(_exports_dir(out)), "--name",
                          _asset_name(out))]
    return s


@renders("aseprite export")
def _r_ase_export(r: dict, ctx: Ctx) -> Summary:
    s = Summary(f"Wrote {ctx.p(r.get('out', ''))} ({_plural(int(r.get('frame_count') or 0), 'frame')}, "
                f"{_plural(len(r.get('layers') or []), 'layer')}, {r.get('color_depth')}-bit)")
    if r.get("tags"):
        s.lines.append("tags " + ", ".join(str(t.get("name")) for t in r["tags"] if isinstance(t, dict)))
    if r.get("palette_snapped_pixels"):
        s.warnings.append(f"{r['palette_snapped_pixels']} pixels snapped to the palette")
    return s


@renders("aseprite import")
def _r_ase_import(r: dict, ctx: Ctx) -> Summary:
    out = r.get("out_dir", "")
    s = Summary(f"Extracted {_plural(len(r.get('files') or []), 'frame')} ({_size(r.get('size'))}) "
                f"{ctx.style.arrow} {ctx.p(out, True)}", status=_status(r))
    if r.get("animations"):
        s.lines.append("animations " + ", ".join(r["animations"]))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    s.next = [ctx.cmd("mode8", "export", ctx.arg(out), "--out-dir", ctx.arg(_exports_dir(out)), "--name",
                      _asset_name(out))]
    return s


@renders("verify")
def _r_verify(r: dict, ctx: Ctx) -> Summary:
    ok = r.get("pass") is not False
    n = r.get("assets_checked")
    failed = r.get("failed_assets") or []
    title = (f"{_plural(int(n), 'asset')} checked: " if n is not None else "") + ("all good" if ok else "problems found")
    s = Summary(title, status="fail" if not ok else ("warn" if r.get("warnings") else "ok"))
    for a in failed[:5]:
        errs = a.get("errors") or []
        s.problems.append(f"{a.get('file')}: {_msg(errs[0]) if errs else 'failed'}")
    if len(failed) > 5:
        s.problems.append(f"+{len(failed) - 5} more files")
    anims = r.get("animations")
    if isinstance(anims, dict):
        bad = [k for k, v in anims.items() if isinstance(v, dict) and not v.get("pass", True)]
        first = next((v for v in anims.values() if isinstance(v, dict)), {})
        limits = ""
        if first.get("max_foot_drift_allowed") is not None:
            scaled = any((first.get("limits_scaled") or {}).values())
            limits = ctx.style.dim(f"  (feet {first['max_foot_drift_allowed']} px, size "
                                   f"{first.get('max_bbox_jitter_allowed')} px" + (", scaled to the frame height"
                                                                                   if scaled else "") + ")")
        s.lines.append(f"{_plural(len(anims), 'animation')} checked, {len(anims) - len(bad)} stable" + limits)
        for k in bad[:3]:
            issues = anims[k].get("issues") or []
            s.problems.append(f"animation {k}: {_msg(issues[0]) if issues else 'unstable'}")
    qs = r.get("quality_summary")
    if isinstance(qs, dict):
        s.lines.append(f"quality: {qs.get('sprites_with_warnings', 0)}/{qs.get('sprites_checked', 0)} sprites with "
                       f"warnings")
    probe = r.get("godot_probe")
    if isinstance(probe, dict):
        s.lines.append(f"Godot probe {'passed' if probe.get('pass') else 'failed'}"
                       + (f" (dx {probe.get('dx')})" if probe.get("dx") is not None else ""))
    render = r.get("godot_render")
    if isinstance(render, dict):
        diff = render.get("diff") if isinstance(render.get("diff"), dict) else {}
        n_diff = diff.get("diff_pixels", render.get("diff_pixels"))
        txt = f"Godot render of {render.get('scene', 'the scene')} {'passed' if render.get('pass') else 'failed'}"
        if n_diff is not None:
            txt += f" ({_plural(int(n_diff), 'pixel')} differ from the golden)"
        s.lines.append(txt)
        if render.get("image"):
            s.lines.append(f"frame {ctx.style.arrow} {ctx.p(render['image'])}")
        if isinstance(render.get("failure"), dict) and not render.get("pass"):
            s.problems.append(f"Godot render: {_msg(render['failure'])}")
        for e in (render.get("errors") or [])[:2]:
            s.problems.append(f"Godot: {_short(e)}")
    masks = r.get("tint_masks") or []
    if masks:
        s.lines.append(ctx.style.dim(f"{_plural(len(masks), 'font tint mask')} skipped by the palette check"))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    if not ok and failed:
        f0 = failed[0].get("file")
        base = ctx.args.get("assets_dir") or ""
        if f0:
            s.next.append(ctx.cmd("mode8", "lint", ctx.arg(os.path.join(base, f0)), "--fix"))
    return s


@renders("doctor")
def _r_doctor(r: dict, ctx: Ctx) -> Summary:
    st = ctx.style
    env = r.get("environment") or {}
    url = r.get("comfy_url", "")
    ok = r.get("pass") is not False
    s = Summary("Mode 8 is ready for AI generation" if ok else "Mode 8 is not ready for AI generation yet",
                status="ok" if ok else "fail")
    missing_extras = []
    if env:
        extras = dict(env.get("extras") or {})
        missing_extras = [k for k, v in extras.items() if not v]
        tools = [f"{k} {st.ok if v else st.fail}" for k, v in extras.items()]
        tools.append(f"godot {st.ok if env.get('godot') else st.fail}")
        s.lines.append(st.dim(f"mode8 {env.get('mode8_version')} {st.dot} Python {env.get('python')} {st.dot} "
                              f"{env.get('platform')} {st.dot} " + " ".join(tools)))
    extra_fix = (f'pip install "mode8[{",".join(missing_extras)}]"' + st.dim("   # optional: "
                 + " and ".join({"mcp": "the MCP server", "studio": "Studio"}.get(e, e) for e in missing_extras))
                 if missing_extras else "")
    source = {"env": "from COMFY_URL", "project": "from mode8.toml"}.get(str(r.get("comfy_url_source")), "")
    if not r.get("reachable"):
        fail = r.get("failure") or {}
        why = _why_unreachable(fail.get("msg", "")) if fail.get("msg") else ""
        s.lines.append(f"{st.red(st.fail)} ComfyUI not reachable at {url}" +
                       (f" ({', '.join(b for b in (why, source) if b)})" if why or source else ""))
        s.lines.append(st.dim("offline commands (draft, tile, anim, export, studio ...) work without it"))
        start = r.get("comfy_start") or "python main.py --listen 127.0.0.1 --port 8188"
        s.next = [f"start ComfyUI: {start}",
                  "mode8 doctor --comfy-url http://HOST:PORT" + st.dim("   # if it runs elsewhere"), extra_fix]
        return s
    system = r.get("system") or {}
    dev = ", ".join(_device(d) for d in system.get("devices") or [] if d)
    s.lines.append(f"{st.green(st.ok)} ComfyUI {system.get('comfyui_version') or ''} at {url}"
                   + (st.dim(f" ({source})") if source else "") + (f" {st.dot} {_short(dev, 50)}" if dev else ""))
    if r.get("comfy_start"):
        where = {"env": "MODE8_COMFY_START", "project": "mode8.toml comfy_start"}.get(
            str(r.get("comfy_start_source")), "configured")
        s.lines.append(st.dim(f"restart if it dies: {_short(r['comfy_start'], 60)} (opt-in, {where})"))
    missing = {m.get("filename"): m for m in r.get("missing_models") or []}
    uses = r.get("preset_art_types") or {}
    for preset, ready in (r.get("presets") or {}).items():
        used = st.dim(f"  ({', '.join(uses[preset])})") if uses.get(preset) else ""
        if ready:
            s.lines.append(f"{st.green(st.ok)} {preset} ready{used}")
            continue
        files = [m["filename"] for m in missing.values() if preset in (m.get("presets") or [])]
        nodes = (r.get("missing_nodes") or {}).get(preset) or []
        why = []
        if files:
            why.append(f"missing {_plural(len(files), 'model')}: {_names(files, 2)}")
        if nodes:
            why.append(f"missing {_plural(len(nodes), 'node')}: {_names(nodes, 3)}")
        s.lines.append(f"{st.red(st.fail)} {preset}: {'; '.join(why) or 'not ready'}{used}")
    total = sum(int(m.get("size_bytes") or 0) for m in missing.values())
    for cmd in r.get("setup_commands") or []:
        s.next.append(ctx.relativize(cmd) + (st.dim(f"   # about {_gb(total)}") if total else ""))
    if r.get("missing_nodes"):
        s.next.append("update ComfyUI (the FLUX.2 Klein and Z-Image nodes ship in core)")
    if ok:
        s.next = ['mode8 gen "red potion in a round flask" --art-type icon --colors 12 --out potion.png']
    s.next.append(extra_fix)
    return s


def _device(name: str) -> str:
    """``cuda:0 AMD Radeon Graphics : native`` -> ``AMD Radeon Graphics``."""
    text = re.sub(r"^\w+:\d+\s+", "", str(name))
    return re.sub(r"\s*:\s*\w+$", "", text).strip()


def _why_unreachable(msg: str) -> str:
    low = msg.lower()
    for needle, why in (("refused", "connection refused"), ("timed out", "timed out"),
                        ("name or service", "unknown host"), ("nodename", "unknown host"),
                        ("no route", "no route to host")):
        if needle in low:
            return why
    return _short(msg, 60)


def _gb(n: Any) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.0f} MB"
    if n >= 1e3:
        return f"{n / 1e3:.0f} KB"
    return f"{int(n)} B"


@renders("setup")
def _r_setup(r: dict, ctx: Ctx) -> Summary:
    st = ctx.style
    files = r.get("files") or []
    by = {}
    for f in files:
        by.setdefault(f.get("status"), []).append(f)
    dry = bool(r.get("dry_run"))
    todo = by.get("would_download", [])
    if dry:
        total = sum(int(f.get("size_bytes") or 0) for f in todo)
        title = (f"Would download {_plural(len(todo), 'model')} ({_gb(total)}) into {ctx.p(r.get('comfy_dir'), True)}"
                 if todo else f"All {r.get('preset')} models are already in {ctx.p(r.get('comfy_dir'), True)}")
        s = Summary(title, status="info" if todo else "ok")
    else:
        failed = by.get("failed", [])
        got = by.get("downloaded", [])
        s = Summary(f"{_plural(len(got), 'model')} downloaded" + (f", {len(failed)} failed" if failed else "")
                    + f" ({r.get('preset')})", status="fail" if failed else "ok")
    labels = {"exists": st.green(st.ok), "downloaded": st.green(st.ok), "would_download": st.cyan("+"),
              "failed": st.red(st.fail), "skipped": st.yellow(st.warn)}
    width = max((len(str(f.get("filename", ""))) for f in files), default=10)
    for f in files:
        size = f.get("bytes") or f.get("size_bytes")
        status = f.get("status")
        note = {"exists": "already there", "downloaded": "downloaded", "would_download": "to download",
                "skipped": f.get("reason", "skipped"), "failed": _short((f.get("failure") or {}).get("msg", ""), 60)}
        if status == "would_download" and f.get("partial_bytes"):
            note["would_download"] = f"resumes at {_gb(f['partial_bytes'])}"
        if status == "failed" and f.get("partial_bytes"):
            note["failed"] += f" ({_gb(f['partial_bytes'])} kept; run setup again to resume)"
        s.lines.append(f"{labels.get(status, ' ')} {str(f.get('filename')).ljust(width)}  "
                       f"{(_gb(size) if size else '').rjust(7)}  {st.dim(note.get(status, ''))}".rstrip())
    s.warnings = [str(w) for w in r.get("warnings") or []]
    if dry and todo:
        s.next = [ctx.cmd("mode8", "setup", "--comfy-dir", ctx.arg(r.get("comfy_dir", ".")), "--preset",
                          r.get("preset", "kleinedit"))]
    elif not dry:
        s.next = ["mode8 doctor"]
    return s


@renders("skill")
def _r_skill(r: dict, ctx: Ctx) -> Summary:
    from .skill import format_mcp_config_human

    if "content" in r:
        s = Summary("", status="info")
        s.lines = str(r["content"]).splitlines()
        return s
    if "files" in r and "target" in r:
        files = r.get("files") or []
        s = Summary(f"Installed Mode 8 skill for {r['target']} ({r.get('scope', 'project')}) {ctx.style.arrow} {ctx.p(r.get('root'), True)}")
        for path in files:
            s.lines.append(f"  {ctx.p(path)}")
        s.next = ["mode8 skill --mcp-config all", "mode8 doctor"]
        return s
    if "configs" in r:
        s = Summary(f"MCP client setup ({r.get('target', 'all')})", status="info")
        for line in format_mcp_config_human(r):
            s.lines.append(line)
        s.next = ["mode8 skill --install claude", "mode8 mcp"]
        return s
    s = Summary(f"Mode 8 bundled agent skill {ctx.style.arrow} {ctx.p(r.get('skill_path'))}", status="info")
    targets = r.get("targets") or []
    s.lines.append(f"install targets: {', '.join(targets)}")
    mcp_cfg = r.get("mcp_config") or {}
    for line in format_mcp_config_human(mcp_cfg)[:2]:
        s.lines.append(line)
    s.next = ["mode8 skill --install claude", "mode8 skill --install codex --global", "mode8 skill --mcp-config all"]
    return s


@renders("schema")
def _r_schema(r: dict, ctx: Ctx) -> Summary:
    sections = r.get("sections") or [k for k in r if k not in ("ok", "mode8_version", "schema_version")]
    s = Summary(f"Mode 8 contract (schema v{r.get('schema_version')}, mode8 {r.get('mode8_version')})",
                status="info")
    s.lines.append("sections: " + ", ".join(sections))
    s.lines.append(st_dim(ctx, "the schema is a machine document; it prints as JSON when piped"))
    s.next = ["mode8 schema --section cli --json", "mode8 schema | python -m json.tool | less"]
    return s


def st_dim(ctx: Ctx, text: str) -> str:
    return ctx.style.dim(text)


@renders("layers list")
def _r_layers_list(r: dict, ctx: Ctx) -> Summary:
    layers = r.get("layers")
    name = r.get("asset")
    if not layers:
        s = Summary(f"{name} is a flat asset (no layer stack)", status="info")
        s.lines.append(st_dim(ctx, f"master sha256 {str(r.get('master_sha256'))[:12]}…"))
        root = ctx.args.get("project_root")
        s.next = [ctx.cmd("mode8", "layers", "add", *(["--project-root", ctx.arg(root)] if root else []),
                          "--asset", name, "--name", "Paint")]
        return s
    s = Summary(f"{name}: {_plural(len(layers), 'layer')} (bottom {ctx.style.arrow} top)", status="info")
    iw = max(len(str(layer.get("id"))) for layer in layers)
    nw = max(len(str(layer.get("name", ""))) for layer in layers)
    for layer in layers:
        flags = []
        if not layer.get("visible", True):
            flags.append("hidden")
        op = int(layer.get("opacity", 255))
        if op != 255:
            flags.append(f"opacity {op}")
        s.lines.append(f"{ctx.style.bold(str(layer.get('id')).ljust(iw))}  {str(layer.get('name', '')).ljust(nw)}  "
                       f"{ctx.style.dim(', '.join(flags))}".rstrip())
    undo = [w for w, ok in (("undo", r.get("can_undo")), ("redo", r.get("can_redo"))) if ok]
    if undo:
        s.lines.append(st_dim(ctx, f"can {' and '.join(undo)} in Studio or via MCP"))
    return s


_LAYER_VERBS = {"add": "added", "set": "changed", "delete": "deleted", "reorder": "moved", "merge_down": "merged",
                "flatten": "flattened", "duplicate": "duplicated", "init": "made a layer stack for"}


@renders("layers add", "layers set", "layers delete", "layers reorder", "layers merge-down", "layers flatten")
def _r_layers_edit(r: dict, ctx: Ctx) -> Summary:
    """The summary of a journaled layer edit. The journal entry id (a timestamp) stays in the JSON only, so the
    same command prints the same text every time (manual transcripts)."""
    action = str(r.get("action", "edit"))
    layers = r.get("layers") if isinstance(r.get("layers"), list) else None
    lid = r.get("merged") or r.get("layer_id") or ""
    names = {str(l.get("id")): str(l.get("name") or "") for l in layers or [] if isinstance(l, dict)}
    label = f"{names[lid]} ({lid})" if names.get(lid) and names[lid] != lid else str(lid)
    if action == "merge_down" and r.get("layer_id"):
        target = str(r["layer_id"])
        label += f" into {names.get(target) or target}"
    verb = _LAYER_VERBS.get(action, action.replace("_", " "))
    title = f"{r.get('asset')}: {verb} layer {label}" if label and action != "flatten" else f"{r.get('asset')}: {verb}"
    count = f" {ctx.style.dot} {_plural(len(layers), 'layer')} now" if layers is not None else ""
    s = Summary(title.rstrip() + count)
    s.lines.append(st_dim(ctx, "journaled: undo it in Studio or with the MCP tool mode8_project_undo"))
    return s


@renders("list")
def _r_list(r: dict, ctx: Ctx) -> Summary:
    what = r.get("what")
    st = ctx.style
    if what == "palettes":
        pals = r.get("palettes") or []
        s = Summary(f"{_plural(len(pals), 'palette')}", status="info")
        width = max((len(p.get("name", "")) for p in pals), default=10)
        for p in pals:
            sw = "".join(st.swatch(c, 1) for c in (p.get("colors") or [])[:48])
            src = st.dim(" project") if p.get("source") == "project" else ""
            s.lines.append(f"{p.get('name', '').ljust(width)}  {str(p.get('count', '')).rjust(2)}  {sw}{src}".rstrip())
        s.next = ["mode8 draft knight_right --palette " + (pals[0]["name"] if pals else "NAME") + " --out hero.png"]
        return s
    if what == "formats" and isinstance(r.get("formats"), dict):
        return _r_list_formats(r, ctx)
    items = r.get("items") or []
    s = Summary(f"{_plural(len(items), r.get('label') or 'item')}", status="info")
    width = max((len(str(i.get("name", ""))) for i in items), default=8)
    if sum(1 for i in items if i.get("about")) * 3 < len(items):  # mostly bare names: pack them in columns
        marked = [str(i.get("name", "")) + ("*" if i.get("about") else "") for i in items]
        cols = max(1, (ctx.width - 4) // (width + 3))
        for row in range(0, len(marked), cols):
            s.lines.append("".join(n.ljust(width + 3) for n in marked[row:row + cols]).rstrip())
        notes = sorted({str(i["about"]) for i in items if i.get("about")})
        if notes:
            s.lines.append(st.dim(f"* {', '.join(notes)}"))
    else:
        room = max(24, ctx.width - width - 6)
        for i in items:
            about = _pack_facts(_short(i.get("about", ""), 240), room) or [""]
            s.lines.append(f"{str(i.get('name', '')).ljust(width)}  {st.dim(about[0])}".rstrip())
            s.lines += [" " * (width + 2) + st.dim(ln) for ln in about[1:]]
    if r.get("example"):
        s.next = [r["example"]]
    return s


def _r_list_formats(r: dict, ctx: Ctx) -> Summary:
    """`mode8 list formats`: one block per command, each format with what it is for (files with --json)."""
    import textwrap

    st = ctx.style
    cat = r["formats"]
    count = sum(len(info.get("formats") or {}) for info in cat.values())
    s = Summary(f"{_plural(count, 'format')} for {_plural(len(cat), 'command')}", status="info")
    width = max((len(f) for info in cat.values() for f in info.get("formats") or {}), default=8)
    room = max(24, ctx.width - (2 + 2 + width + 2))  # compose indent + block indent + name column
    for command, info in cat.items():
        default = ",".join(info.get("default") or [])
        s.lines.append(st.bold(f"mode8 {command} --formats") + st.dim(f"  (default: {default})" if default else ""))
        if info.get("always"):
            always = textwrap.wrap(f"always writes {info['always']}", max(24, ctx.width - 6),
                                   break_long_words=False)
            s.lines += [st.dim(f"  {ln}" if i == 0 else f"    {ln}") for i, ln in enumerate(always)]
        for fmt, row in (info.get("formats") or {}).items():
            about = str(row.get("about") or "")
            if row.get("stability") not in (None, "stable"):
                about += f" ({row['stability']})"
            lines = textwrap.wrap(about, room, break_long_words=False) or [""]
            s.lines.append(f"  {fmt.ljust(width)}  {lines[0]}")
            s.lines += [" " * (width + 4) + ln for ln in lines[1:]]
    s.next = [r["example"]] if r.get("example") else []
    return s


@renders("compose vn", "compose iso")
def _r_compose(r: dict, ctx: Ctx) -> Summary:
    st = ctx.style
    kind = r.get("kind") or "scene"
    w, h = (r.get("size") or [0, 0])[:2]
    ok = r.get("pass") is not False
    label = "VN cutscene" if kind == "vn" else "isometric scene"
    head = (f"Composed {label} {st.arrow} {ctx.p(r.get('out', ''))} ({w}x{h}, {_plural(r.get('colors', 0), 'color')})"
            if ok else f"Composed {label} {st.arrow} {ctx.p(r.get('out', ''))}, but lint failed")
    s = Summary(head, status=_status(r))
    if kind == "vn":
        bits = []
        if r.get("bust"):
            bits.append("bust placed")
        if r.get("wrapped_lines"):
            bits.append(_plural(len(r["wrapped_lines"]), "dialogue line"))
        if bits:
            s.lines.append(" · ".join(bits))
    elif kind == "iso":
        bits = [_plural(r.get("cells", 0), "cell")]
        if r.get("entities"):
            bits.append(_plural(r["entities"], "entity", "entities"))
        if r.get("hud_panels"):
            bits.append(_plural(len(r["hud_panels"]), "HUD panel"))
        s.lines.append(" · ".join(bits))
    if r.get("preview"):
        s.lines.append(f"preview {st.arrow} {ctx.p(r['preview'])}")
    for e in ((r.get("lint") or {}).get("errors") or [])[:5]:
        s.problems.append(_msg(e))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    return s


def _r_generic(r: dict, ctx: Ctx, command: str) -> Summary:
    s = Summary(f"mode8 {command} done" if r.get("pass") is not False else f"mode8 {command}: checks failed",
                status=_status(r))
    for key in ("out", "file", "out_dir", "sheet", "project_root"):
        if isinstance(r.get(key), str) and r[key]:
            s.lines.append(f"{key.replace('_', ' ')} {ctx.style.arrow} {ctx.p(r[key], key.endswith('dir'))}")
    if isinstance(r.get("files"), list):
        s.lines.append(_plural(len(r["files"]), "file") + " written")
    for e in (r.get("errors") or [])[:5]:
        s.problems.append(_msg(e))
    s.warnings = [str(w) for w in r.get("warnings") or []]
    s.next = [ctx.relativize(c) for c in r.get("next") or [] if isinstance(c, str)]
    return s


def render_report(command: str, report: dict, ctx: Ctx | None = None) -> str:
    """The terminal summary of `report` (the JSON report of ``mode8 <command>``)."""
    ctx = ctx or Ctx()
    fn = _RENDERERS.get(command) or _RENDERERS.get(command.split(" ")[0])
    try:
        summary = fn(report, ctx) if fn else _r_generic(report, ctx, command)
    except Exception:  # noqa: BLE001 - a renderer bug must never hide a finished command's result
        if os.environ.get("MODE8_DEBUG"):
            raise
        summary = _r_generic(report, ctx, command)
    return compose(summary, ctx)


# ------------------------------------------------------------------------------------------- errors

def render_error(error: dict, ctx: Ctx | None = None, usage: str | None = None, example: str | None = None) -> str:
    """At most three stderr lines for an error object: the message, "did you mean", and the next step."""
    ctx = ctx or Ctx()
    st = ctx.style
    hint = error.get("hint")
    raw = str(error.get("msg", ""))
    if isinstance(hint, str) and hint and raw.endswith(hint) and len(raw) > len(hint):
        raw = raw[: -len(hint)].rstrip()  # BackendError messages end with their own hint: say it once
    msg = _short(raw, 400)
    lines = [f"{st.red(st.bold('error:'))} {msg}"]
    sugg = [str(x) for x in error.get("suggestions") or []]
    if sugg:
        lines.append(f"  did you mean {' or '.join(st.bold(x) for x in sugg[:3])}?")
    if hint:
        lines.append(f"  {st.dim(str(hint))}")
    elif usage and len(lines) < 3:
        lines.append(f"  {st.dim(_short(usage, 200))}")
    if example and len(lines) < 3:
        lines.append(f"  {st.dim('example: ' + example)}")
    return "\n".join(lines[:3])


# ----------------------------------------------------------------------------------------- progress

class Progress:
    """A one-line, self-updating stderr status (``label  detail  elapsed  ETA``) for long-running commands.

    It redraws every half second so the elapsed time (and an ETA counting down) keeps moving between
    events, never wider than the terminal (a wrapped line could not be redrawn in place), and erases itself
    when done. :meth:`log` prints a line that stays (one per finished candidate) above the status line.
    Use only when stderr is a terminal (:meth:`maybe`)."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    INTERVAL = 0.5  # seconds between redraws

    def __init__(self, label: str, stream: Any = None, style: Style | None = None, detail: str = "") -> None:
        self.label = label
        self.stream = stream or sys.stderr
        self.style = style or style_for(self.stream)
        self.detail = detail
        self.t0 = time.monotonic()
        self._eta_at: float | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._width = 0
        self.draws = 0

    @classmethod
    def maybe(cls, label: str, enabled: bool = True, detail: str = "") -> "Progress | None":
        return cls(label, detail=detail) if enabled and _isatty(sys.stderr) else None

    def __enter__(self) -> "Progress":
        self._draw()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        with self._lock:
            self._clear()
            self.stream.flush()

    def update(self, detail: str, eta: float | None = None) -> None:
        """New status text; `eta` (seconds left, None for unknown) counts down until the next update."""
        with self._lock:
            self.detail = detail
            self._eta_at = time.monotonic() + eta if eta is not None and eta >= 0 else None
        self._draw()

    def log(self, line: str) -> None:
        """Print `line` above the status line, where it stays."""
        with self._lock:
            self._clear()
            try:
                self.stream.write(line + "\n")
            except (OSError, ValueError):
                self._stop.set()
                return
        self._draw()

    def _run(self) -> None:
        while not self._stop.wait(self.INTERVAL):
            self._draw()

    def _clear(self) -> None:
        try:
            self.stream.write("\r" + " " * self._width + "\r")
        except (OSError, ValueError):
            self._stop.set()
        self._width = 0

    def text(self, now: float | None = None) -> str:
        """The status line as drawn at `now` (plain text, clipped to the terminal width)."""
        now = time.monotonic() if now is None else now
        el = int(now - self.t0)
        frames = self.FRAMES if self.style.unicode else "|/-\\"
        spin = frames[int((now - self.t0) * 2) % len(frames)]
        head = f"{spin} {self.label}"
        tail = [_clock(el)]
        left = int(self._eta_at - now + 0.999) if self._eta_at is not None else 0
        if left > 0:  # an estimate that ran out says nothing: drop it until the next update
            tail.append(f"about {_clock(left)} left")
        limit = max(10, output_width(self.stream) - 1)
        ell = "…" if self.style.unicode else "~"
        detail = self.detail
        while True:  # too wide: drop the ETA first, then shorten the detail, then clip the whole line
            text = "  ".join(p for p in (head, detail, *tail) if p)
            over = len(text) - limit
            if over <= 0:
                return text
            if len(tail) > 1:
                tail = tail[:1]
            elif detail and len(detail) - over >= 12:
                detail = detail[: len(detail) - over - 1] + ell
            else:
                return text[: limit - 1] + ell

    def _draw(self) -> None:
        with self._lock:
            if self._stop.is_set() and self._thread is not None:
                return
            text = self.text()
            pad = max(0, self._width - len(text))
            self._width = len(text)
            try:
                self.stream.write("\r" + self.style.dim(text) + " " * pad)
                self.stream.flush()
                self.draws += 1
            except (OSError, ValueError):
                self._stop.set()


def _clock(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60}:{seconds % 60:02d}"


# What a `mode8.gen` progress event's ``stage`` means, in words (unknown stages are shown as they come).
STAGE_WORDS = {
    "queued": "queued on ComfyUI",
    "running": "rendering",
    "waiting": "waiting for ComfyUI",
    "loading": "loading models",
    "sampling": "sampling",
    "decoding": "decoding",
    "saving": "saving",
    "finishing": "finishing",
    "downloading": "downloading the render",
    "pixelizing": "pixelizing",
    "waiting_for_backend": "ComfyUI stopped answering, waiting for it",
}


def gen_progress_callback(progress: Progress, total: int, kind: str = "gen") -> Callable[[dict], None]:
    """An ``on_progress`` callback for `mode8.gen` / `mode8.inpaint` / cast events that drives `progress`.

    The status line says which candidate is rendering, its stage (queued, loading models, sampling step 4/8,
    decoding, pixelizing ...), the elapsed time and, once a candidate has finished or the sampler reports
    steps, about how long is left. Every finished candidate leaves one line above it (passes, or the rule it
    failed). `kind` is ``"gen"``, ``"inpaint"`` (the verdict comes from the composited result) or ``"cast"``.
    Events are read tolerantly: unknown kinds and keys are ignored."""
    st = progress.style
    total = max(1, int(total or 1))
    state: dict[str, Any] = {"index": None, "cand_t0": None, "sample_t0": None, "step0": 0, "durations": [],
                             "done": 0, "verdicts": set(), "group": None, "prefix": ""}

    def cand(idx: Any) -> str:
        return state["prefix"] + (f"candidate {idx}/{total}" if isinstance(idx, int) else "candidate")

    def group_of(event: dict) -> tuple[Any, str]:
        """(the run a candidate index belongs to, its label): a cast member, an icon of a set
        (``icon`` / ``icons``) or a frame of an animation (``frame`` / ``frames``); candidate numbers restart
        in each."""
        for key, keys in (("member", None), ("icon", "icons"), ("frame", "frames")):
            value = event.get(key)
            if value is None or value is False:
                continue
            if keys is None:
                return (key, value), f"{value}  "
            of = event.get(keys)
            return (key, value), f"{key} {value}/{of}  " if isinstance(of, int) else f"{key} {value}  "
        return None, ""

    def eta(step: int | None = None, steps: int | None = None) -> float | None:
        """Seconds left: the rest of this candidate plus the candidates still to come (None: no estimate yet,
        i.e. before the first finished candidate or two sampler steps)."""
        now = time.monotonic()
        durs = state["durations"]
        per = durs[-1] if durs else None
        left_here = None
        if step is not None and steps and state["sample_t0"] is not None and step > state["step0"]:
            rate = (now - state["sample_t0"]) / (step - state["step0"])
            left_here = rate * (steps - step)
            if per is None and state["cand_t0"] is not None:
                per = (now - state["cand_t0"]) + left_here
        elif per is not None and state["cand_t0"] is not None:
            left_here = max(0.0, per - (now - state["cand_t0"]))
        if per is None or left_here is None:
            return None
        idx = state["index"] if isinstance(state["index"], int) else state["done"] + 1
        return left_here + per * max(0, total - idx)

    def start(idx: Any) -> None:
        if idx != state["index"]:
            state["index"], state["cand_t0"], state["sample_t0"] = idx, time.monotonic(), None

    def verdict(idx: Any, ok: bool, rules: list | None, extra: str = "") -> None:
        if (state["group"], idx) in state["verdicts"]:
            return
        state["verdicts"].add((state["group"], idx))
        took = time.monotonic() - state["cand_t0"] if state["cand_t0"] is not None and idx == state["index"] else None
        if took is not None:
            state["durations"].append(took)
        state["done"] += 1
        rules = [str(r) for r in rules or []]
        why = "passes checks" if ok else ", ".join(RULE_WORDS.get(r, r.replace("_", " ")) for r in rules[:2]) or \
            "fails checks"
        mark = st.green(st.ok) if ok else st.red(st.fail)
        clock = f"  {_clock(int(took))}" if took is not None else ""
        progress.log(f"  {mark} {cand(idx)}{clock}  {why}{extra}")

    def cb(event: dict) -> None:
        kind_ = event.get("event")
        idx = event.get("index")
        group, prefix = group_of(event)
        if group != state["group"]:
            state["group"], state["prefix"], state["index"], state["pass"] = group, prefix, None, None
        step, steps = event.get("step"), event.get("steps") or event.get("total") or event.get("max")
        # The second-pass number (T1-1): ``pass`` (an int, never the bool verdict of a ``scored`` event) of
        # ``passes``.
        pass_i, passes = event.get("pass"), event.get("passes")
        if type(pass_i) is int and type(passes) is int and passes > 1 and kind_ != "scored":
            state["pass"] = (idx, pass_i, passes)
        held = state.get("pass")
        # sampler steps and stages come without the pass number: they belong to the pass last submitted
        tag = f" pass {held[1]}/{held[2]}" if held and held[0] == idx else ""
        if kind_ in ("submitted", "progress") and isinstance(idx, int):
            start(idx)
        if isinstance(step, int) and isinstance(steps, int) and steps > 0 and kind_ in (None, "progress"):
            if state["sample_t0"] is None or step < state["step0"]:  # first step seen (or a new pass)
                state["sample_t0"], state["step0"] = time.monotonic(), step
            progress.update(f"{cand(idx)}{tag}  sampling step {min(step, steps)}/{steps}", eta(step, steps))
            return
        if kind_ == "progress":
            stage = str(event.get("stage") or "rendering")
            progress.update(f"{cand(idx)}{tag}  {STAGE_WORDS.get(stage, stage.replace('_', ' '))}", eta())
        elif kind_ == "submitted":
            attempt = event.get("attempt")
            again = " (second try)" if isinstance(attempt, int) and attempt > 1 else ""
            progress.update(f"{cand(idx)}{tag}  queued on ComfyUI{again}", eta())
        elif kind_ == "rendered":
            progress.update(f"{cand(idx)}{tag}  pixelizing", eta())
        elif kind_ == "scored" and kind != "inpaint":
            verdict(idx, bool(event.get("pass")), event.get("failed_rules"))
        elif kind_ == "composited":
            rules = [e.get("rule") for e in event.get("lint_errors") or [] if isinstance(e, dict)]
            changed = event.get("changed_pixels")
            extra = st.dim(f"  {changed} px changed") if isinstance(changed, int) else ""
            verdict(idx, bool(event.get("pass")), rules, extra)
        elif kind_ == "retry":
            progress.log(f"  {st.yellow(st.warn)} {cand(idx)}  {_short(event.get('reason') or 'failed', 90)}; "
                         "trying it once more")
        elif kind_ == "failed":
            fail = event.get("failure") or {}
            state["verdicts"].add((state["group"], idx))
            state["done"] += 1
            progress.log(f"  {st.red(st.fail)} {cand(idx)}  {_short(fail.get('msg') or 'failed', 120)}")
        elif kind_ == "member_start":
            progress.update(f"cast member {event.get('name')}")
        elif kind_ == "member_done":
            ok = bool(event.get("pass"))
            progress.log(f"  {st.green(st.ok) if ok else st.red(st.fail)} {event.get('name')}  "
                         f"{'passes checks' if ok else 'fails checks'}")
        elif kind_ and kind_ != "scored":
            progress.update(str(kind_).replace("_", " "))

    return cb


def download_progress_callback(progress: Progress) -> Callable[[dict], None]:
    """An ``on_progress`` callback for :func:`mode8.doctor.setup_models` download events."""
    state = {"t": time.monotonic(), "done": 0, "rate": 0.0}

    def cb(event: dict) -> None:
        name = event.get("filename", "")
        done = int(event.get("bytes_done") or 0)
        total = int(event.get("bytes_total") or 0)
        now = time.monotonic()
        dt = now - state["t"]
        if dt >= 1.0:
            inst = (done - state["done"]) / dt if done >= state["done"] else 0.0
            state["rate"] = inst if not state["rate"] else 0.7 * state["rate"] + 0.3 * inst
            state["t"], state["done"] = now, done
        pct = f"{done / total:.0%}" if total else ""
        rate = state["rate"]
        eta = ""
        if rate > 0 and total:
            left = int((total - done) / rate)
            eta = f"ETA {left // 60}m{left % 60:02d}s"
        idx = f"[{event.get('index')}/{event.get('count')}] " if event.get("count") else ""
        progress.update(f"{idx}{name}  {_gb(done)}/{_gb(total) if total else '?'}  {pct}  "
                        f"{_gb(rate) + '/s' if rate else ''}  {eta}".rstrip())

    return cb


__all__ = [
    "DOCS_URL",
    "FORMATS",
    "FORMAT_ENV",
    "WIDTH_ENV",
    "Ctx",
    "Progress",
    "Style",
    "Summary",
    "compose",
    "download_progress_callback",
    "gen_progress_callback",
    "output_width",
    "render_error",
    "render_report",
    "resolve_format",
    "style_for",
]
