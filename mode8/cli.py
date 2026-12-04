"""mode8.cli: Unified CLI for Mode 8 offline agentic pixel-art workflows.

Every command builds one JSON report. Piped (or ``--json`` / ``MODE8_FORMAT=json``) the CLI prints it
as the JSON envelope on stdout; on a terminal (or ``--human``) it prints a short human summary
(:mod:`mode8.humanize`) and errors go to stderr in at most three lines. Run inside a project (a directory at
or below a ``mode8.toml``), ``--palette`` defaults to the project's ``default_palette``, ``gen`` sprites to its
``default_size`` and ``--project-root`` to that project (:func:`mode8.project.project_defaults`).
"""
from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import os
import pathlib
import re
import sys

from PIL import Image

from .errors import (InputError, NotFoundError, as_input_error, load_json_file, require_dir, require_file,
                     require_output_file, require_path, suggest, validate_output_name)
from . import __version__
from .exitcodes import CHECK_FAILED, OK, RUNTIME, USAGE
from .limits import check_size
from .limits import MAX_CANDIDATES, MAX_CANVAS_SIDE, MAX_EXTRUDE, MAX_FPS, MAX_PADDING, MAX_RENDER_RES, MAX_SCALE
from .anim import RIGS, animate_sprite, load_rig_file, save_anim_sheet, write_timing_sidecar
from .aseprite import export_aseprite_to_pngs, write_aseprite, write_aseprite_layers
from .autotile import AUTOTILE_FORMATS, EDGE_STYLES, OUTLINE_COLORS, TRANSITIONS, VIEWS, export_autotile
from .compose import BUST_ALIGNS, compose_iso, compose_vn
from .doctor import run_doctor, setup_models
from .drafts import ARCHETYPES, draft_from_image, make_draft
from .engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS
from .engines.unity import MAX_PIXELS_PER_UNIT, validate_pixels_per_unit
from .boxes import SCENE_KINDS
from .export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS, export_sprites, load_animations_file
from .font import FONT_CHARSETS, FONT_EXPORT_FORMATS, MAX_EXPORT_SCALE, export_font
from .fx import FX_KINDS, FX_MAX_FRAMES, FX_OUTLINES, generate_fx
from .gen import (ART_TYPE_ORDER, BACKEND_WAIT_S, BG_MODES, PRESETS, PROMPT_MODES, REMOVED_ART_TYPES, generate_asset,
                  generate_icon_set)
from .inpaint import INPAINT_PRESETS, generate_cast, inpaint_region
from .lint import GATE_PROFILES, fix_sprite_image, lint_sprite
from .parts import default_parts_map, propose_parts_from_draft, render_parts_overlay, render_parts_rig, save_parts_map
from .pixelize import DITHERS, METRICS, load_palette
from .errors import ConflictError, error_payload
from .project import (ACTORS, DEFAULT_ASSET_SIZE, DEFAULT_COMFY_URL, Mode8Project, find_project_root, init_project,
                      project_defaults, resolve_comfy_url, resolve_project_palette)
from .recolor import collect_sprite_paths, export_palette_shader, recolor_sprites, sprite_colors
from .tile import SHADOW_KINDS, TILE_KINDS, VARIANT_KINDS, generate_tile
from .ui import MATERIAL_SLOTS, UI_FORMATS, UI_KINDS, UI_STYLES, generate_ui
from .verify import run_verify

# Largest UI-kit piece side `mode8 ui --size` accepts (the same cap as MCP's `mode8_ui`).
UI_MAX_SIDE = MAX_CANVAS_SIDE
# `mode8 list <what>`.
LIST_TOPICS = ("palettes", "archetypes", "tiles", "rigs", "templates", "art-types", "fx", "materials", "formats")


def run_stdio_server() -> int:
    """`mode8 mcp` (the MCP SDK is imported only now, so no other command pays for it)."""
    from .mcp_server import run_stdio_server as run

    return run()


def _parse_size(s: str | None) -> tuple[int, int] | None:
    if not s:
        return None
    parts = s.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"size must be WxH, got '{s}'")
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError:
        raise argparse.ArgumentTypeError(f"size must be WxH with integer dimensions, got '{s}'") from None
    if w <= 0 or h <= 0:
        raise argparse.ArgumentTypeError(f"size dimensions must be positive, got '{s}'")
    return (w, h)


def _positive_int(s: str) -> int:
    try:
        v = int(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"expected a positive integer, got '{s}'") from None
    if v < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer (>= 1), got '{s}'")
    return v


def _parse_csv(s: str | None) -> list[str] | None:
    if not s:
        return None
    items = [p.strip() for p in s.split(",") if p.strip()]
    return items or None


def _emissive_arg(value: str | None) -> str | list[str]:
    """`auto` / one color stay a string; `#a,#b` becomes a list."""
    items = _parse_csv(value)
    if not items:
        return "auto"
    return items[0] if len(items) == 1 else items


def _project() -> dict | None:
    """The defaults of the project the current directory is in (:func:`mode8.project.project_defaults`), once."""
    if not _OUT.project_loaded:
        _OUT.project = project_defaults()
        _OUT.project_loaded = True
    return _OUT.project


def _resolve_opt_palette(p: str | None, param: str = "palette", project_default: bool = False) -> str | None:
    """`p` resolved to a palette file: a file path, a palette of the current project (``palettes/<name>.gpl``)
    or a bundled name. With `project_default`, an omitted palette is the project's ``default_palette``
    (recorded in the report's ``project_defaults``); otherwise None stays None. An unknown palette is an
    InputError naming `param`, with ``suggestions`` and a next step."""
    proj = _project()
    root = proj["root"] if proj else None
    if not p:
        if not (project_default and proj and proj.get("default_palette")):
            return None
        try:
            path = resolve_project_palette(proj["default_palette"], root, param=param)
        except InputError as exc:
            raise InputError(f"mode8.toml default_palette {proj['default_palette']!r} is not a palette file, a "
                             "project palette or a bundled palette", param=param, path=proj["config"],
                             suggestions=exc.extra.get("suggestions") or [],
                             hint=f"fix default_palette in {proj['config']} or pass --{param.replace('_', '-')}"
                             ) from None
        _OUT.applied["palette"] = proj["default_palette"]
        return path
    try:
        return resolve_project_palette(p, root, param=param)
    except InputError as exc:
        exc.extra.setdefault("hint", "all palettes: mode8 list palettes")
        raise


def _project_root_arg(value: str | None, *, required: bool) -> str:
    """``--project-root``: the given directory, else the project the current directory is in; without one
    `required` is an InputError and otherwise ``.`` (a new project is initialized there)."""
    if value:
        return value
    root = find_project_root()
    if root is not None:
        _OUT.applied["project_root"] = str(root)
        return str(root)
    if required:
        raise InputError("not inside a Mode 8 project (no mode8.toml here or above); pass --project-root DIR",
                         param="project_root", hint="cd into a project, or create one: mode8 init my-game")
    return "."


def _parse_offset(s: str) -> tuple[int, int]:
    """`X,Y` integer pixel offset (may be negative)."""
    parts = [p.strip() for p in str(s).split(",")]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"offset must be X,Y (two integers), got '{s}'")
    try:
        return (int(parts[0]), int(parts[1]))
    except ValueError:
        raise argparse.ArgumentTypeError(f"offset must be X,Y with integer values, got '{s}'") from None


def _parse_margins(s: str) -> tuple[int, int, int, int]:
    """`L,T,R,B` 9-slice margins (non-negative integers)."""
    parts = [p.strip() for p in str(s).split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError(f"margins must be L,T,R,B (four integers), got '{s}'")
    try:
        values = tuple(int(p) for p in parts)
    except ValueError:
        raise argparse.ArgumentTypeError(f"margins must be L,T,R,B with integer values, got '{s}'") from None
    if any(v < 0 for v in values):
        raise argparse.ArgumentTypeError(f"margins must be non-negative, got '{s}'")
    return values  # type: ignore[return-value]


class _PositionalKinds(argparse.Action):
    """Positional alias for `--kinds` that shares `dest='kinds'` without clobbering defaults or flags."""

    def __call__(self, parser, namespace, values, option_string=None):
        vals = [v for v in (values or []) if str(v).strip()]
        if not vals:
            return
        if getattr(namespace, "_kinds_from_flag", False):
            setattr(namespace, "_kinds_conflict", (" ".join(vals), getattr(namespace, self.dest, None)))
        setattr(namespace, self.dest, ",".join(vals))
        setattr(namespace, "_kinds_from_pos", True)


class _FlagKinds(argparse.Action):
    """Flag `--kinds` action sharing `dest='kinds'` and flagging conflicts with positional `kinds`."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, "_kinds_from_pos", False):
            setattr(namespace, "_kinds_conflict", (getattr(namespace, self.dest, None), values))
        setattr(namespace, self.dest, values)
        setattr(namespace, "_kinds_from_flag", True)


def _resolve_kinds(args: argparse.Namespace, *, cmd: str, default: str | None = None, example: str = "") -> str:
    """Validate `kinds` resolved from positional `kinds` or `--kinds` (rejecting both at once)."""
    conflict = getattr(args, "_kinds_conflict", None)
    if conflict is not None:
        pos_s, flag_s = conflict
        raise InputError(
            f"pass {cmd} kinds either positionally ({pos_s!r}) or with --kinds ({flag_s!r}), not both",
            param="kinds",
            hint="drop either the positional kind(s) or --kinds",
        )
    if args.kinds is not None:
        return args.kinds
    if default is not None:
        return default
    raise InputError(
        f"mode8 {cmd} needs kind(s) via positional argument or --kinds",
        param="kinds",
        hint=example or f"e.g. mode8 {cmd} --kinds ...",
    )


def _check_formats(spec: str | None, allowed: tuple[str, ...], what: str) -> list[str] | None:
    """Comma-separated `--formats` list validated against `allowed` (InputError -> exit 2).

    An explicitly empty selection (``--formats ""`` / ``,``) is an error, not "the default" (same rule
    as MCP and Studio); ``None`` (flag omitted) stays ``None``.
    """
    formats = _parse_csv(spec)
    if spec is not None and not formats:
        raise InputError(f"no {what} formats given; omit --formats for the default or choose from {', '.join(allowed)}",
                         param="formats", hint=f"choose from {', '.join(allowed)}")
    unknown = [f for f in formats or [] if f not in allowed]
    if unknown:
        raise InputError(f"unknown {what} format(s) {', '.join(unknown)}; choose from {', '.join(allowed)}",
                         param="formats", suggestions=[s for u in unknown for s in suggest(u, allowed)][:3],
                         hint="what each one writes: mode8 list formats")
    return formats


# `mode8.starters` is imported lazily (only `mode8 init --template` / `--list-templates` need it); this
# mirrors its TEMPLATES for --help text only. Validation always uses the real module.
STARTER_TEMPLATES = ("platformer", "topdown", "isometric", "scifi")


def _starters():
    from . import starters

    return starters


def _export_format_help() -> str:
    stable = ",".join(f for f in ENGINE_FORMATS if f not in EXPERIMENTAL_ENGINE_FORMATS)
    experimental = ",".join(f for f in ENGINE_FORMATS if f in EXPERIMENTAL_ENGINE_FORMATS)
    engines = f"engine exports {stable}" + (f", plus {experimental} (experimental)" if experimental else "")
    return ("Comma-separated formats: atlas,godot,gif,godot_scene,normal,emission; "
            f"{engines} (default: atlas,godot,gif; a project asset in a Godot starter: godot,godot_scene)")


EMISSIVE_HELP = ("Emission-map glow selection: a preset (auto: light sources only: flames, lamps, neon, effects; "
                 "never cloth, skin, gold trim or lit surfaces; neon: cool neon/magic hues; flame: warm fire/embers; "
                 "none: no emission) and/or comma-separated #rrggbb colors, e.g. auto | neon | flame | none | "
                 "#rrggbb[,...] | neon,#ffcc00")


def _add_emissive_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--emissive", default="auto", metavar="SPEC", help=EMISSIVE_HELP + " (default: auto)")
    p.add_argument("--emissive-min-chroma", type=float, default=0.13, metavar="C",
                   help="Minimum OKLab chroma for preset-detected emissive pixels (default: 0.13)")
    p.add_argument("--emissive-min-lightness", type=float, default=0.58, metavar="L",
                   help="Minimum OKLab lightness 0..1 for preset-detected emissive pixels (default: 0.58)")
    p.add_argument("--emissive-exclude", default=None, metavar="COLORS",
                   help="Comma-separated #rrggbb colors that never glow (e.g. a bright skin or UI color)")


def _bevel_arg(value: str) -> float | str:
    """``--bevel auto`` or a radius in pixels."""
    if str(value).strip().lower() == "auto":
        return "auto"
    try:
        v = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected auto or a radius in pixels, got '{value}'") from None
    if v <= 0:
        raise argparse.ArgumentTypeError(f"bevel must be > 0 (or auto), got '{value}'")
    return v


def _add_normal_args(p: argparse.ArgumentParser, what: str) -> None:
    p.add_argument("--bevel", type=_bevel_arg, default="auto", metavar="PX|auto",
                   help=f"{what}bevel radius in pixels, or auto (from the sprite size) (default: auto)")
    p.add_argument("--relief", type=float, default=2.0, metavar="R",
                   help=f"{what}interior relief from the art's own shading, 0..8 (0 = flat bevel only; default: 2.0)")
    p.add_argument("--strength", type=float, default=2.0, metavar="S", help=f"{what}strength (default: 2.0)")
    p.add_argument("--levels", type=int, default=8, metavar="N", help=f"{what}quantization levels (default: 8)")


def _emissive_kwargs(args: argparse.Namespace) -> dict:
    return {
        "emissive": _emissive_arg(args.emissive),
        "emissive_min_chroma": args.emissive_min_chroma,
        "emissive_min_lightness": args.emissive_min_lightness,
        "emissive_exclude": _parse_csv(args.emissive_exclude),
    }


def _add_sheet_cols(p: argparse.ArgumentParser) -> None:
    p.add_argument("--sheet-cols", type=_positive_int, default=12, metavar="N",
                   help="Contact sheet columns before wrapping to a new row (default: 12)")


def _add_quality_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--quality", action="store_true",
                   help="Also run the advisory pixel-art quality checks (orphan pixels, jaggies, ramp harmony)")
    p.add_argument("--quality-strict", action="store_true",
                   help="Like --quality, but quality warnings fail the command (exit 1)")
    p.add_argument("--quality-rules", default=None, metavar="RULES",
                   help="Comma-separated subset of orphan_pixels,jaggies,ramp_harmony (implies --quality)")


def _quality_rules(args: argparse.Namespace) -> list[str] | None:
    from .quality import QUALITY_RULES

    rules = _parse_csv(args.quality_rules)
    bad = [r for r in rules or [] if r not in QUALITY_RULES]
    if bad:
        raise InputError(f"unknown --quality-rules {', '.join(bad)}; choose from {', '.join(QUALITY_RULES)}",
                         param="quality_rules", suggestions=[s for b in bad for s in suggest(b, QUALITY_RULES)][:3],
                         hint=f"choose from {', '.join(QUALITY_RULES)}")
    return rules


def _quality_requested(args: argparse.Namespace) -> bool:
    return bool(args.quality or args.quality_strict or args.quality_rules)


@contextlib.contextmanager
def _review_sheet_cols(fn, sheet_cols: int):
    """Make `mode8.gen` review sheets wrap at `sheet_cols` for one `fn` call that has no such option.

    Yields the extra kwargs to pass to `fn` (``{"sheet_cols": n}`` when it supports the option itself).
    Otherwise the review-sheet renderer is wrapped for the duration of the call (CLI: one call per process).
    """
    try:
        supported = "sheet_cols" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        supported = False
    if supported:
        yield {"sheet_cols": sheet_cols}
        return
    if sheet_cols == 12:
        yield {}
        return
    from . import sheet as sheet_mod

    original = sheet_mod.render_contact_sheet

    def wrapped(*a, **kw):
        kw.setdefault("max_cols", sheet_cols)
        return original(*a, **kw)

    sheet_mod.render_contact_sheet = wrapped
    try:
        yield {}
    finally:
        sheet_mod.render_contact_sheet = original


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class _Out:
    """Per-invocation output state: the resolved format, styles, command path and applied project defaults."""

    def __init__(self) -> None:
        self.reset()

    def reset(self, fmt: str | None = None, quiet: bool = False) -> None:
        self.format = fmt or "json"
        self.quiet = quiet
        self.held: dict | None = None  # with --quiet: the report, printed only if the command fails a check
        self.cmd = ""
        self.args: argparse.Namespace | None = None
        self.applied: dict = {}
        self.project: dict | None = None
        self.project_loaded = False
        self.suggestions: list[str] = []
        self.choice_dest: str | None = None
        self.hint: str | None = None

    @property
    def human(self) -> bool:
        return self.format == "human"


_OUT = _Out()


# `mode8 list <what>` for the choice lists that are too long to print in a usage error.
_LIST_FOR_DEST = {"archetype": "archetypes", "kind": "tiles", "rig": "rigs", "art_type": "art-types",
                  "template": "templates", "palette": "palettes", "materials": "materials"}


class _HelpFormatter(argparse.HelpFormatter):
    """Wraps prose but keeps indented lines (examples) and blank lines as written."""

    def __init__(self, prog: str, *a, **kw) -> None:
        from .humanize import output_width

        kw.setdefault("max_help_position", 30)
        if not a:  # MODE8_WIDTH, else the terminal's width (argparse's own default is 2 columns narrower)
            kw.setdefault("width", output_width(sys.stdout) - 2)
        super().__init__(prog, *a, **kw)

    def _fill_text(self, text, width, indent):  # type: ignore[override]
        import textwrap

        out = []
        for line in text.splitlines():
            if not line.strip() or line.startswith(" ") or line.endswith(":"):
                out.append(indent + line)
            else:
                out.append(textwrap.fill(line, width, initial_indent=indent, subsequent_indent=indent))
        return "\n".join(out)


class _Mode8ArgumentParser(argparse.ArgumentParser):
    """argparse parser whose usage errors are also reported as one JSON object on stdout.

    The human-readable usage + message still go to stderr, and the exit code stays 2 (USAGE):
    ``{"ok": false, "error": {"type": "UsageError", "msg": ..., "usage": ...}}`` (plus ``suggestions`` for a
    mistyped command, flag or choice). On a terminal (``--human``) only a short message goes to stderr.

    Prefix abbreviations of long flags are disabled (on every subparser, which inherits this class),
    so only the documented flag names are part of the frozen CLI contract.
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        kwargs.setdefault("formatter_class", _HelpFormatter)
        super().__init__(*args, **kwargs)

    def _check_value(self, action, value):  # type: ignore[override]
        try:
            super()._check_value(action, value)
        except argparse.ArgumentError:
            if action.choices is not None and isinstance(value, str):
                _OUT.suggestions = suggest(value, action.choices)
                _OUT.choice_dest = action.dest
                retired = RETIRED_CHOICES.get((self.prog.removeprefix("mode8").strip(), action.dest, value))
                if retired:
                    _OUT.suggestions, _OUT.hint = list(retired[0]), retired[1]
            raise

    def format_help(self) -> str:  # type: ignore[override]
        if self.prog == "mode8" and any(isinstance(a, argparse._SubParsersAction) for a in self._actions):
            return _top_help(self)
        return super().format_help()

    def error(self, message: str):  # type: ignore[override]
        usage = _ANSI_RE.sub("", self.format_usage()).strip()  # Python 3.14+ may colorize usage
        msg = _ANSI_RE.sub("", message)
        extra = list(_OUT.suggestions)
        err = {"type": "UsageError", "msg": msg, "usage": usage}
        if extra:
            err["suggestions"] = extra
        if _OUT.hint:
            err["hint"] = _OUT.hint
        if _OUT.human:
            hint = _OUT.hint or _usage_hint(self, msg)
            short = _short_usage_msg(msg)
            for action in self._actions:  # "missing <action>" -> "missing <action>: list, add, ..."
                if isinstance(action, argparse._SubParsersAction) and action.metavar and action.metavar in short:
                    short = short.replace(action.metavar, f"{action.metavar} ({', '.join(action.choices)})")
            _print_human_error({**err, "msg": short, **({"hint": hint} if hint else {})}, self)
            self.exit(USAGE)
        print(json.dumps({"ok": False, "error": err}), flush=True)
        self.print_usage(sys.stderr)
        tail = (f"\n  did you mean {' or '.join(extra)}?" if extra else "") + (f"\n  {_OUT.hint}" if _OUT.hint
                                                                               else "")
        self.exit(USAGE, f"{self.prog}: error: {message}{tail}\n")


def _short_usage_msg(msg: str) -> str:
    """argparse's message without the full choice list (the suggestion / `mode8 list` hint replaces it)."""
    m = re.match(r"argument (\S+): invalid choice: '([^']*)' \(choose from (.*)\)$", msg)
    if m:
        name, value, choices = m.groups()
        what = {"cmd": "command", "<command>": "command"}.get(name, name.strip("{}<>").lower())
        n = choices.count(",") + 1
        if n <= 6:
            return f"unknown {what} '{value}' (choose from {choices.replace(chr(39), '')})"
        return f"unknown {what} '{value}'"
    m = re.match(r"the following arguments are required: (.*)$", msg)
    if m:
        return f"missing {m.group(1)}"
    m = re.match(r"unrecognized arguments: (.*)$", msg)
    if m:
        return f"unknown option {m.group(1)}" if m.group(1).startswith("-") else f"unexpected {m.group(1)}"
    m = re.match(r"argument (\S+): (.*)$", msg)
    if m:
        return f"{m.group(1)}: {m.group(2)}"
    return msg


def _usage_hint(parser: argparse.ArgumentParser, msg: str) -> str | None:
    if "invalid choice" in msg:
        listing = _LIST_FOR_DEST.get(_OUT.choice_dest or "")
        if _OUT.choice_dest in ("cmd",):
            return "all commands: mode8 --help"
        if listing:
            return f"all of them: mode8 list {listing}"
        return f"see: {parser.prog} --help"
    examples = COMMAND_EXAMPLES.get(parser.prog.removeprefix("mode8").strip())
    if msg.startswith(("the following arguments are required", "unrecognized arguments")) and examples:
        return f"example: {examples[0]}"
    return f"see: {parser.prog} --help"


def _print_human_error(err: dict, parser: argparse.ArgumentParser | None = None) -> None:
    from .humanize import Ctx, render_error, style_for

    print(render_error(err, Ctx(style_for(sys.stderr))), file=sys.stderr, flush=True)


# ------------------------------------------------------------------------------------------ help text

# One example (or a few) per command path; shown by `mode8 <cmd> --help` and in usage errors.
COMMAND_EXAMPLES: dict[str, list[str]] = {
    "init": ["mode8 init my-game --template platformer", "mode8 init my-game", "mode8 init --list-templates",
             "mode8 init --refresh-godot      (inside a starter: re-export its art into godot/)"],
    "list": ["mode8 list palettes", "mode8 list archetypes", "mode8 list formats"],
    "draft": ["mode8 draft knight_right --out drafts/hero.png",
              "mode8 draft slime --palette gameboy_dmg --size 48x40 --out drafts/slime.png",
              "mode8 draft --source concept.png --size 64x72 --out drafts/hero.png"],
    "gen": ['mode8 gen "armored knight, side view" --draft drafts/hero.png --out sprites/hero.png',
            'mode8 gen "red potion in a round flask" --art-type icon --colors 12 --out icons/potion.png'],
    "inpaint": ['mode8 inpaint sprites/hero.png "golden helmet" --mask masks/head.png --palette nes_crimson_hero '
                "--out sprites/hero_gold.png"],
    "icons": ['mode8 icons "red potion" "iron sword" "gold coin" --out-dir icons --sheet shots/icons.png',
              'mode8 icons "heart" "key" --palette nes_crimson_hero --out-dir icons'],
    "cast": ["mode8 cast cast.json --out-dir cast --dry-run"],
    "parts": ["mode8 parts sprites/hero.png --rig humanoid --out parts/hero.png --overlay shots/hero_parts.png"],
    "anim": ["mode8 anim sprites/hero.png --rig humanoid --out-dir frames/hero --sheet shots/hero_anim.png",
             "mode8 anim sprites/hero.png --rig humanoid --frames idle,walk --out-dir frames/hero"],
    "tile": ["mode8 tile brick --out tiles/brick.png", "mode8 tile chest --palette nes_master_gothic --out props/chest.png",
             "mode8 tile grass --variants 8 --out tiles/grass.png", "mode8 tile tree --shadow --out props/tree.png"],
    "autotile": ["mode8 autotile grass --out-dir tiles/grass",
                 "mode8 autotile grass_water --layout blob47 --out-dir tiles/shore",
                 "mode8 autotile tiles/brick.png --layout blob47 --out-dir tiles/brick"],
    "aseprite": ["mode8 aseprite export frames/hero --out hero.aseprite",
                 "mode8 aseprite import hero.aseprite --out-dir frames/hero"],
    "aseprite export": ["mode8 aseprite export frames/hero --out hero.aseprite --fps 10",
                        "mode8 aseprite export --project-root . --asset hero --layered --out hero.aseprite"],
    "aseprite import": ["mode8 aseprite import hero.aseprite --out-dir frames/hero"],
    "lint": ["mode8 lint sprites/hero.png --quality",
             "mode8 lint sprites/hero.png --fix --out sprites/hero_fixed.png"],
    "pixelize": ["mode8 pixelize photo.png --size 64x64 --colors 16 --out pixel.png"],
    "export": ["mode8 export frames/hero --out-dir exports/hero --name hero",
               "mode8 export frames/hero --out-dir exports/web --name hero --formats atlas,pixi,phaser",
               "mode8 export hero      (inside a project: the asset's frames, timing and boxes)"],
    "ui": ["mode8 ui --out-dir exports/ui --style rounded --sheet shots/ui.png"],
    "font": ["mode8 font --out-dir exports/font --outline '#000000' --scale 2"],
    "import": ["mode8 import sheet.png --name hero --cell-size 64x72",
               "mode8 import hero.aseprite --name hero --layers keep"],
    "maps": ["mode8 maps frames/hero --out-dir exports/hero/maps"],
    "recolor": ["mode8 recolor frames/hero --out-dir frames/hero_bone --target-palette nes_bone_knight"],
    "fx": ["mode8 fx --kinds explosion,sparkle --size 32x32 --out-dir fx --sheet shots/fx.png",
           "mode8 fx --kinds hitflash,dissolve --source sprites/hero.png --out-dir fx/hero"],
    "compose": [
        'mode8 compose vn backdrop.png --bust bust.png --speaker Detective --text "The last train left." --palette pc98_16 --out scene.png',
        "mode8 compose iso map.json --palette isometric_terracotta --out tactics.png",
    ],
    "compose vn": [
        'mode8 compose vn backdrop.png --bust bust.png --speaker Detective --text "The last train left at midnight." --palette pc98_16 --out scene.png'
    ],
    "compose iso": [
        "mode8 compose iso map.json --palette isometric_terracotta --out tactics.png"
    ],
    "doctor": ["mode8 doctor", "mode8 doctor --comfy-url http://192.168.1.20:8188"],
    "setup": ["mode8 setup --dry-run", "mode8 setup --preset kleinedit", "mode8 setup --comfy-dir ~/ComfyUI --preset all"],
    "skill": ["mode8 skill", "mode8 skill --install claude", "mode8 skill --install codex --global",
              "mode8 skill --mcp-config all"],
    "verify": ["mode8 verify --assets-dir frames --check-anim",
               "mode8 verify --assets-dir exports --exclude '*_sheet.png,*_atlas.png'"],
    "layers": ["mode8 layers list --asset hero",
               "mode8 layers add --asset hero --image-path edits/scar.png --name Scar"],
    "layers list": ["mode8 layers list --asset hero"],
    "layers add": ["mode8 layers add --asset hero --image-path edits/scar.png --name Scar"],
    "layers set": ["mode8 layers set --asset hero --layer-id layer-1 --opacity 128"],
    "layers delete": ["mode8 layers delete --asset hero --layer-id layer-1"],
    "layers reorder": ["mode8 layers reorder --asset hero --order base,layer-2,layer-1"],
    "layers merge-down": ["mode8 layers merge-down --asset hero --layer-id layer-1"],
    "layers flatten": ["mode8 layers flatten --asset hero"],
    "mcp": ['mode8 mcp      (agent config: {"command": "mode8", "args": ["mcp"]})'],
    "studio": ["mode8 studio my-game", "mode8 studio . --port 8500 --no-browser"],
    "schema": ["mode8 schema --section limits", "mode8 schema > mode8-schema.json"],
}

# The top-level help: every command in a task group, in this order.
COMMAND_GROUPS: list[tuple[str, list[str]]] = [
    ("Start", ["init", "list", "doctor", "setup", "skill"]),
    ("Create", ["draft", "tile", "autotile", "ui", "font", "fx", "compose", "pixelize", "recolor"]),
    ("Animate", ["parts", "anim"]),
    ("Check", ["lint", "verify"]),
    ("Export", ["export", "maps", "aseprite"]),
    ("AI", ["gen", "icons", "inpaint", "cast"]),
    ("Project", ["import", "layers", "schema"]),
    ("Servers", ["studio", "mcp"]),
]


def _epilog(path: str, more: str = "") -> str:
    ex = COMMAND_EXAMPLES.get(path, [])
    text = ("Examples:\n" if len(ex) > 1 else "Example:\n") + "\n".join(f"  {e}" for e in ex) if ex else ""
    return text + (f"\n\n{more}" if more else "")


def _top_help(ap: argparse.ArgumentParser) -> str:
    from .humanize import DOCS_URL, style_for

    st = style_for(sys.stdout)
    helps: dict[str, str] = {}
    for action in ap._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {a.dest: a.help or "" for a in action._choices_actions}
    groups = [(g, [c for c in cmds if c in helps]) for g, cmds in COMMAND_GROUPS]
    listed = {c for _, cmds in groups for c in cmds}
    rest = [c for c in helps if c not in listed]
    if rest:
        groups.append(("More", rest))
    gw = max(len(g) for g, _ in groups) + 2
    cw = max(len(c) for c in helps) + 2
    out = [f"{st.bold('Mode 8')} {__version__} {st.dot} pixel art for games: draft, generate, animate, export. "
           "Offline.", "",
           f"{st.bold('Usage:'.ljust(gw))}mode8 <command> [options]  {st.dot}  mode8 help <command>  {st.dot}  "
           "mode8 --version"]
    for group, cmds in groups:
        out.append("")
        for i, c in enumerate(cmds):
            label = st.bold(group.ljust(gw)) if i == 0 else " " * gw
            out.append(f"{label}{st.cyan(c.ljust(cw))}{helps[c]}")
    out += ["",
            f"{st.bold('Output:'.ljust(gw))}--human | --json  human on a terminal, JSON when piped; {FORMAT_ENV_NAME}",
            f"{' ' * gw}-q, --quiet       nothing on success; errors and failed checks print",
            f"{st.bold('Begin:'.ljust(gw))}mode8 init my-game --template platformer",
            f"{st.bold('Manual:'.ljust(gw))}{DOCS_URL}"]
    return "\n".join(out) + "\n"


PASSES_HELP = ("Render passes, 1 or 2: 2 hands the reduced first repaint back to the model to clean it up on the "
               "target pixel grid (sharper, about 30%% slower)")


GODOT_PREFIX_HELP = ("How the Godot resources reference their PNGs: omit (or 'relative') for paths relative to each "
                     ".tres/.tscn, which work wherever the folder sits in a project, or a res:// folder the files "
                     "are imported under, e.g. res://assets (default: relative)")


def _add_comfy_url(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--comfy-url", default=None, metavar="URL",
                        help="ComfyUI server URL (default: COMFY_URL, else comfy_url of the nearest mode8.toml at or "
                        f"above the current directory, else {DEFAULT_COMFY_URL})")


class _DefaultStr(str):
    """A ``str`` default that tells "flag omitted" apart from the same value given explicitly (identity check)."""


# `mode8 layers ... --actor` default: `layers list` refuses an explicit --actor (it journals nothing).
_DEFAULT_ACTOR = _DefaultStr("cli")

PALETTE_HELP = ("Palette: a bundled name (mode8 list palettes), a project palette (palettes/<name>.gpl) or a "
                ".gpl/.hex/.txt file (default inside a project: mode8.toml default_palette)")


def _regroup(parser: argparse.ArgumentParser, groups: dict[str, list[str]]) -> None:
    """Show `parser`'s options under titled sections in --help (presentation only: dests, order of parsing
    and the schema are unchanged)."""
    by_flag = {o: a for a in parser._actions for o in a.option_strings}
    for title, flags in groups.items():
        group = parser.add_argument_group(title)
        for flag in flags:
            action = by_flag[flag]
            for g in parser._action_groups:
                if action in g._group_actions and g is not group:
                    g._group_actions.remove(action)
            if action not in group._group_actions:
                group._group_actions.append(action)


# The report-format switches (BC14). They are read from anywhere on the command line before parsing
# (:func:`_take_format_flags`), so they work before or after the subcommand; the parsers carry them only so
# `--help` and `mode8 schema` document them.
FORMAT_FLAGS = {"--json": "json", "--human": "human"}
FORMAT_ENV_NAME = "MODE8_FORMAT"
# `-q` / `--quiet`: like the format switches, global and accepted anywhere on the line.
QUIET_FLAGS = ("-q", "--quiet")
QUIET_HELP = ("Print nothing when the command succeeds and no progress line: errors and failed checks still "
              "print, and the exit code says how it went")


def _add_format_option(parser: argparse.ArgumentParser, top: bool = False) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--json", dest="format", action="store_const", const="json",
                       default=None if top else argparse.SUPPRESS,
                       help="Print the JSON envelope (default when piped; or MODE8_FORMAT=json)")
    group.add_argument("--human", dest="format", action="store_const", const="human",
                       default=argparse.SUPPRESS,
                       help="Print a short human summary (default on a terminal; or MODE8_FORMAT=human)")
    parser.add_argument(*QUIET_FLAGS, dest="quiet", action="store_true",
                        default=False if top else argparse.SUPPRESS, help=QUIET_HELP)


def _add_format_everywhere(ap: argparse.ArgumentParser) -> None:
    """`--json` / `--human` on the top-level parser and on every subcommand that prints a report."""
    _add_format_option(ap, top=True)
    stack = [ap]
    while stack:
        p = stack.pop()
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sp in action.choices.items():
                    if name in ("mcp", "studio"):
                        continue  # long-running servers: no report
                    if not any(isinstance(a, argparse._SubParsersAction) for a in sp._actions):
                        _add_format_option(sp)
                    stack.append(sp)


def _build_parser() -> argparse.ArgumentParser:
    ap = _Mode8ArgumentParser(
        prog="mode8",
        description="Mode 8: Offline, agent-first draft-guided pixel-art & zero-boiling sprite animation pipeline.",
    )
    ap.add_argument("--version", action="version", version=f"mode8 {__version__}", help="Print the version and exit")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>")

    def cmd(parent, name: str, summary: str, description: str, path: str | None = None, more: str = ""):
        return parent.add_parser(name, help=summary, description=description, epilog=_epilog(path or name, more))

    # mode8 init
    p_init = cmd(sub, "init", "Create a project, or a ready-to-run starter (--template)",
                 "Initialize a Mode 8 project directory (mode8.toml, assets/, .mode8/), optionally from a starter "
                 "template with ready-made assets, a UI kit and a font.")
    p_init.add_argument("directory", nargs="?", default=".", help="Project root directory (default: .)")
    p_init.add_argument("--name", default=None, help="Project name in mode8.toml (default: the directory name)")
    p_init.add_argument("--default-palette", default=None, metavar="PALETTE",
                        help="mode8.toml default_palette (default: nes_crimson_hero; set by the template with "
                        "--template)")
    p_init.add_argument("--default-size", default=None, metavar="WxH",
                        help=f"mode8.toml default_size, as WxH, each side 1..{MAX_CANVAS_SIDE} (default: 64x72)")
    p_init.add_argument("--comfy-url", default=None, metavar="URL",
                        help=f"mode8.toml comfy_url: the ComfyUI server URL (default: {DEFAULT_COMFY_URL})")
    p_init.add_argument("--template", default=None, metavar="TEMPLATE",
                        help="Scaffold a starter project with deterministic assets: " + ", ".join(STARTER_TEMPLATES))
    p_init.add_argument("--force", action="store_true",
                        help="With --template: overwrite existing template assets instead of skipping them")
    p_init.add_argument("--list-templates", action="store_true", help="Print the starter templates and exit")
    p_init.add_argument("--refresh-godot", action="store_true",
                        help="In an existing starter: re-export the art into godot/ with this Mode 8 (actors, "
                        "animated fixtures and props; project.godot, scenes, scripts, tiles, UI and font are kept)")
    p_init.add_argument("--assets", default=None, metavar="NAMES",
                        help="With --refresh-godot: only these comma-separated assets (default: every asset that "
                        "has a Godot export)")

    # mode8 list
    p_ls = cmd(sub, "list", "List palettes, archetypes, tiles, rigs, templates, ...",
               "List the names a flag accepts: bundled and project palettes (with swatches on a terminal), draft "
               "archetypes, tile kinds, animation rigs, starter templates, art types, FX kinds, the material "
               "ramps palettes declare (ui --materials) and the --formats of export, autotile, ui and font.")
    p_ls.add_argument("what", nargs="?", default=None, choices=LIST_TOPICS, metavar="WHAT",
                      help=f"One of: {', '.join(LIST_TOPICS)} (default: a count of each)")

    # mode8 draft
    p_dr = cmd(sub, "draft", "Pose blockout: side, top-down, portrait or isometric",
               "Draw a shaded 1x pose blockout of an archetype (side, top-down, portrait, isometric or sci-fi, lit "
               "from the top left): the shape guide for mode8 gen, or a placeholder sprite on its own. With "
               "--source, turn any concept render into a draft instead.")
    p_dr.add_argument("archetype", nargs="?", default=None, choices=ARCHETYPES, metavar="ARCHETYPE",
                      help="What to draw, e.g. knight_right, slime, topdown_hero (all: mode8 list archetypes); "
                      "omit with --source")
    p_dr.add_argument("--pose", default=None, metavar="POSE",
                      help="Draw the archetype in this pose instead of at rest, e.g. walk_0, windup, attack, jump, "
                      "hurt (an archetype's poses: mode8 list archetypes --json; default: idle)")
    p_dr.add_argument("--source", default=None, metavar="IMAGE",
                      help="Make the draft from this concept image instead (keys the background, crops, reduces "
                      "and quantizes it; needs --size)")
    p_dr.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_dr.add_argument("--size", default=None, metavar="WxH",
                      help=f"WxH, each side 1..{MAX_CANVAS_SIDE} (default: the archetype's size, e.g. knight 64x72; "
                      "required with --source). An archetype's Mode 8 1.0 size is drawn natively too")
    p_dr.add_argument("--colors", type=_positive_int, default=None, metavar="N",
                      help="With --source: color count of the draft when no --palette is given (default: 16)")
    p_dr.add_argument("--key-color", default=None, metavar="#RRGGBB",
                      help="With --source: the image's background color (default: measured on its border)")
    p_dr.add_argument("--out", required=True, metavar="PNG", help="Output PNG path")

    # mode8 gen
    p_g = cmd(sub, "gen", "Draft-guided pixel art from a prompt (local ComfyUI)",
              "Generate pixel art via a local ComfyUI: render candidates one at a time (a draft-guided run cleans "
              "each one up in a second pass on the target pixel grid), resample each on its own pixel grid, cluster "
              "its colors (onto --palette, or an auto palette), gate it with the quality rules and keep the best. "
              "Check the setup first with mode8 doctor.")
    p_g.add_argument("prompt", help="What to draw, in plain words: the subject only (quote it)")
    p_g.add_argument("--out", required=True, metavar="PNG", help="Output PNG path (the best candidate)")
    p_g.add_argument("--palette", default=None,
                     help=PALETTE_HELP.replace("(default inside", "(default: an auto palette; inside"))
    p_g.add_argument("--art-type", default=None, choices=list(ART_TYPE_ORDER), metavar="TYPE",
                     help="Art-type profile supplying preset/size/bg/outline/colors/tiling defaults: "
                     + ", ".join(ART_TYPE_ORDER) + " (terrain tiles: mode8 tile)")
    p_g.add_argument("--colors", type=_positive_int, default=None, metavar="N",
                     help="Color clusters: the auto palette's size, or with --palette how many clusters map onto "
                     "it (default: the --art-type count: sprite/topdown/icon 16, isometric 24, portrait 32, scene 48)")
    p_g.add_argument("--metric", default=None, choices=list(METRICS),
                     help="Color distance for mapping clusters onto --palette (default: oklab)")
    p_g.add_argument("--dither", default=None, choices=list(DITHERS),
                     help="Ordered dither, applied only on smooth gradients (default: none)")
    g_tx = p_g.add_mutually_exclusive_group()
    g_tx.add_argument("--tile-x", dest="tile_x", action="store_const", const=True, default=None,
                      help="Make the result tile seamlessly left/right")
    g_tx.add_argument("--no-tile-x", dest="tile_x", action="store_const", const=False,
                      help="Disable horizontal tiling (even for --art-type tile)")
    g_ty = p_g.add_mutually_exclusive_group()
    g_ty.add_argument("--tile-y", dest="tile_y", action="store_const", const=True, default=None,
                      help="Make the result tile seamlessly up/down")
    g_ty.add_argument("--no-tile-y", dest="tile_y", action="store_const", const=False,
                      help="Disable vertical tiling (even for --art-type tile)")
    p_g.add_argument("--preset", default=None, choices=list(PRESETS),
                     help="ComfyUI workflow preset: kleinedit repaints a --draft, style draws from the prompt alone "
                     "(default: the --art-type preset, else kleinedit)")
    p_g.add_argument("--draft", default=None, metavar="PNG",
                     help="1x pose draft that guides shape and size (from mode8 draft; required by kleinedit)")
    p_g.add_argument("--prompt-mode", default="auto", choices=list(PROMPT_MODES),
                     help="auto: wrap a draft-guided prompt in the repaint instruction; raw: send the prompt "
                     "as written (default: auto)")
    p_g.add_argument("--min-pose-match", type=float, default=None, metavar="R",
                     help="Fail a candidate whose silhouette matches the --draft less than this, 0..1 (default: "
                     "advisory only, reported as pose_match)")
    p_g.add_argument("--ref", default=None, metavar="PNG", help="Reference image for style (e.g. an approved sprite)")
    p_g.add_argument("--size", default=None, metavar="WxH",
                     help=f"Target WxH, each side 1..{MAX_CANVAS_SIDE}: finer art is reduced to it, never "
                     "upsampled (default: the --draft size, else the --art-type size, e.g. sprite 64x72, icon 32x32, "
                     "scene 240x135; inside a project, sprites default to mode8.toml default_size)")
    p_g.add_argument("--bg", default=None, choices=list(BG_MODES),
                     help="Background: transparent (key the backdrop to alpha), fill (key it, then fill with the "
                     "palette's darkest neutral) or keep (the backdrop as drawn) (default: from --art-type: "
                     "portrait fill, scene keep, else transparent)")
    p_g.add_argument("--passes", type=int, default=None, choices=[1, 2], metavar="N",
                     help=PASSES_HELP + " (default: 2 with --draft, else 1)")
    p_g.add_argument("--n", type=int, default=3, metavar="N",
                     help=f"Candidates to render, 1..{MAX_CANDIDATES} (default: 3)")
    p_g.add_argument("--seed", type=int, default=None, metavar="N", help="Base seed; candidate i uses seed + i (default: random)")
    p_g.add_argument("--res", type=int, default=None, metavar="PX",
                     help=f"Render resolution, 1..{MAX_RENDER_RES}: the style preset's render size (default: "
                     "matched to --size, about 7 render pixels per art pixel); draft presets: the first-pass canvas "
                     "(default: 512, 768 or 1024 by draft size)")
    p_g.add_argument("--key-tol", type=int, default=55, metavar="N",
                     help="How far the key color must stay from the outline color (default: 55; the background is "
                     "measured on each render)")
    p_g.add_argument("--key-color", default="auto", metavar="COLOR",
                     help="Key color painted behind the draft: auto, magenta, green, cyan, blue, yellow, orange, "
                     "or #rrggbb (default: auto, the one farthest from the palette)")
    p_g.add_argument("--no-despill", dest="despill", action="store_false",
                     help="Keep key-blended edge pixels (skip edge despill before clustering)")
    g_outline = p_g.add_mutually_exclusive_group()
    g_outline.add_argument("--outline-black", dest="outline_black", action="store_const", const=True,
                           default=None, help="Draw the added outline in #000000 instead of the art's darkest color")
    g_outline.add_argument("--no-outline-black", dest="outline_black", action="store_const", const=False,
                           help="Never add an outline (default: a 1px outline only where the art has none)")
    p_g.add_argument("--backend-wait", type=float, default=BACKEND_WAIT_S, metavar="S",
                     help="Seconds a ComfyUI that stopped answering gets to come back before the run stops, keeping "
                     f"the finished candidates (default: {BACKEND_WAIT_S:g})")
    p_g.add_argument("--midnight-sky", action="store_true",
                     help="Ask for a dark night-sky backdrop instead of a flat key color")
    p_g.add_argument("--sheet", default=None, metavar="PNG", help="Save a zoomed contact sheet PNG for review")
    _add_sheet_cols(p_g)
    p_g.add_argument("--keep-candidates", default=None, metavar="DIR",
                     help="Directory to retain all candidate and raw PNGs")
    p_g.add_argument("--workflow", default=None, metavar="JSON", help="Custom ComfyUI API workflow JSON template path")
    _add_comfy_url(p_g)
    _regroup(p_g, {
        "look": ["--palette", "--art-type", "--colors", "--metric", "--dither", "--tile-x", "--no-tile-x", "--tile-y",
                 "--no-tile-y", "--bg", "--outline-black", "--no-outline-black", "--midnight-sky"],
        "render (ComfyUI)": ["--preset", "--draft", "--prompt-mode", "--ref", "--size", "--n", "--seed", "--passes",
                             "--res",
                             "--key-tol", "--key-color", "--no-despill", "--workflow", "--comfy-url",
                             "--backend-wait"],
        "review": ["--min-pose-match", "--sheet", "--sheet-cols", "--keep-candidates"],
    })

    # mode8 inpaint
    p_inp = cmd(sub, "inpaint", "Regenerate a masked region, keep pinned pixels",
                "Regenerate only a masked region of a sprite via ComfyUI while preserving pinned hand-painted pixels.")
    p_inp.add_argument("master", help="Master sprite PNG")
    p_inp.add_argument("prompt", help="Prompt describing the regenerated region")
    p_inp.add_argument("--mask", required=True, metavar="PNG", help="Mask PNG (opaque/bright pixels = editable region)")
    p_inp.add_argument("--palette", required=True, help="Palette path or bundled name")
    p_inp.add_argument("--out", required=True, metavar="PNG", help="Output PNG path")
    p_inp.add_argument("--pins", default=None, metavar="PNG", help="Optional pinned-pixel mask PNG (preserved verbatim)")
    p_inp.add_argument("--preset", default="kleinedit", choices=list(INPAINT_PRESETS),
                       help="ComfyUI workflow preset (default: kleinedit)")
    p_inp.add_argument("--n", type=int, default=3, metavar="N",
                       help=f"Candidates to render, 1..{MAX_CANDIDATES} (default: 3)")
    p_inp.add_argument("--seed", type=int, default=None, help="Base seed (default: random)")
    p_inp.add_argument("--passes", type=int, default=None, choices=[1, 2], metavar="N",
                       help=PASSES_HELP + " (default: 2)")
    p_inp.add_argument("--no-outline-black", dest="outline_black", action="store_false",
                       help="Do not re-ink the edited region's 1px outer outline in #000000 (default: re-ink it)")
    p_inp.add_argument("--key-tol", type=int, default=55, help="Chroma-key tolerance (default: 55)")
    p_inp.add_argument("--sheet", default=None, metavar="PNG", help="Save a zoomed contact sheet PNG for review")
    _add_sheet_cols(p_inp)
    p_inp.add_argument("--keep-candidates", default=None, metavar="DIR",
                       help="Directory to retain all candidate and raw PNGs")
    p_inp.add_argument("--workflow", default=None, metavar="JSON", help="Custom ComfyUI API workflow JSON template path")
    _add_comfy_url(p_inp)

    # mode8 icons
    p_ic = cmd(sub, "icons", "A matching set of inventory icons (local ComfyUI)",
               "Generate a set of inventory icons that belong together: the first item is drawn from its words, "
               "every other one by repainting that first icon, so pixel size, outline, palette and light carry over. "
               "Writes <out-dir>/01_<item>.png, 02_<item>.png ...")
    p_ic.add_argument("items", nargs="+", metavar="ITEM",
                      help="What each icon shows, in plain words (quote each), e.g. \"red potion\" \"iron sword\"; "
                      "at most 16")
    p_ic.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_ic.add_argument("--palette", default=None,
                      help=PALETTE_HELP.replace("(default inside", "(default: an auto palette; inside"))
    p_ic.add_argument("--colors", type=_positive_int, default=None, metavar="N",
                      help="Color clusters: the auto palette's size, or with --palette how many map onto it "
                      "(default: 16)")
    p_ic.add_argument("--size", default=None, metavar="WxH",
                      help=f"Icon WxH, each side 1..{MAX_CANVAS_SIDE} (default: 32x32)")
    p_ic.add_argument("--n", type=int, default=2, metavar="N",
                      help=f"Candidates per icon, 1..{MAX_CANDIDATES} (default: 2)")
    p_ic.add_argument("--seed", type=int, default=None, metavar="N", help="Base seed (default: random)")
    p_ic.add_argument("--sheet", default=None, metavar="PNG", help="Also save one row of every icon, zoomed, for review")
    p_ic.add_argument("--keep-candidates", action="store_true",
                      help="Keep every candidate under <out-dir>/candidates/")
    _add_comfy_url(p_ic)

    # mode8 cast
    p_cast = cmd(sub, "cast", "Batch-generate a style-locked cast from a manifest",
                 "Batch-generate a style-locked character cast from a JSON/TOML manifest (one gen per member, "
                 "optionally animated and exported).")
    p_cast.add_argument("manifest", help="Cast manifest JSON or TOML file")
    p_cast.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory (one folder per member)")
    p_cast.add_argument("--style-ref", default=None, metavar="PNG",
                        help="Optional approved master sprite to lock style across cast")
    p_cast.add_argument("--dry-run", action="store_true", help="Validate manifest and print planned jobs without ComfyUI")
    p_cast.add_argument("--passes", type=int, default=None, choices=[1, 2], metavar="N",
                        help=PASSES_HELP + " (default: 2, every member is draft-guided)")
    _add_comfy_url(p_cast)

    # mode8 parts
    p_parts = cmd(sub, "parts", "Part map (head, torso, limbs) for a sprite",
                  "Generate a default or auto-proposed indexed part map PNG, the map mode8 anim --parts uses "
                  "to move each body part.")
    p_parts.add_argument("image", help="Master sprite or 1x draft PNG")
    p_parts.add_argument("--out", required=True, metavar="PNG", help="Output indexed parts.png path")
    p_parts.add_argument("--rig", default="humanoid", choices=RIGS, metavar="RIG",
                         help="Rig whose parts to label: " + ", ".join(RIGS) + " (default: humanoid)")
    p_parts.add_argument("--facing", default="right", choices=["left", "right"],
                         help="Direction the sprite faces (default: right)")
    p_parts.add_argument("--propose", action="store_true", help="Auto-infer parts from a 1x draft by color & bands")
    p_parts.add_argument("--overlay", default=None, metavar="PNG", help="Optional colorized RGBA overlay preview PNG")

    # mode8 anim
    p_a = cmd(sub, "anim", "Zero-boil animation frames from a master sprite",
              "Generate pixel-locked animation frames (idle, walk, attack ... per rig) from a master sprite: "
              "parts move, pixels never re-render, so nothing boils.")
    p_a.add_argument("master", help="Approved master sprite PNG")
    p_a.add_argument("--rig", default=None, choices=RIGS, metavar="RIG",
                     help="Built-in proportional rig: " + ", ".join(RIGS))
    p_a.add_argument("--rig-file", default=None, metavar="JSON", help="Custom JSON rig specification file")
    p_a.add_argument("--archetype", default=None, choices=ARCHETYPES, metavar="ARCHETYPE",
                     help="The draft archetype the master was made from, e.g. knight_right: the rig's limbs are "
                     "placed from it instead of fitted to the silhouette (default: fitted)")
    p_a.add_argument("--parts", default=None, metavar="PNG",
                     help="Optional indexed part map PNG (from mode8 parts) to drive part articulation")
    p_a.add_argument("--out-dir", required=True, metavar="DIR", help="Directory for the frame PNGs")
    p_a.add_argument("--prefix", default=None,
                     help="Frame file name prefix (default: the master's file name; the asset name for "
                     "assets/<name>/master.png)")
    p_a.add_argument("--facing", default=None, choices=["left", "right"],
                     help="Direction the master faces (default: the rig's canonical facing)")
    p_a.add_argument("--frames", default=None, help="Comma-separated frame or animation names (e.g. idle,walk)")
    p_a.add_argument("--sheet", default=None, metavar="PNG", help="Optional zoomed animation strip PNG")
    _add_sheet_cols(p_a)

    # mode8 tile
    p_t = cmd(sub, "tile", "Tiles, props, weapons and HUD portraits",
              "Generate deterministic terrain tiles (top-down and side view), props, weapons or HUD portraits, "
              "colored from the palette's named material ramps.")
    p_t.add_argument("kind", choices=TILE_KINDS, metavar="KIND",
                     help="What to make, e.g. grass, ground_top, brick, chest, sword (all: mode8 list tiles)")
    p_t.add_argument("--out", required=True, metavar="PNG", help="Output PNG path")
    p_t.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_t.add_argument("--size", default=None, metavar="WxH",
                     help=f"Optional WxH, each side 1..{MAX_CANVAS_SIDE} (default: the kind's size, e.g. terrain "
                     "16x16; terrain is drawn natively at any size, e.g. 32x32)")
    p_t.add_argument("--source", default=None, metavar="PNG", help="Source sprite PNG (for hud_portrait)")
    p_t.add_argument("--variant", type=int, default=0, metavar="N",
                     help="Terrain and side-view kinds: which variant to draw, 0.. (default: 0); every variant "
                     "tiles seamlessly with every other")
    p_t.add_argument("--variants", type=_positive_int, default=1, metavar="N",
                     help="Terrain and side-view kinds: write N variants, <out>.png, <out>_v1.png ... (default: 1); "
                     "terrain variants are weighted calm / light / feature (the report's weights)")
    p_t.add_argument("--outline-black", action="store_true",
                     help="Props: draw the 1px contour in #000000 instead of the palette's darkest color")
    p_t.add_argument("--shadow", action="store_true",
                     help="Props (trees, rocks, chests ...): also write a contact-shadow decal <out>_shadow.png to "
                     "place under the prop at the same top-left")

    # mode8 autotile
    p_at = cmd(sub, "autotile", "Blob terrain sets + Godot TileSet / Tiled TSX",
               "Generate 16-tile or 47-tile blob autotiles from a tile kind or a base tile PNG, plus a Godot "
               "TileSet (with a physics layer) and a Tiled TSX.")
    p_at.add_argument("source", help="Base tile PNG path, a tile kind (e.g. grass, ground_top) or a two-terrain "
                      "transition (" + ", ".join(TRANSITIONS) + ": the first terrain over the second)")
    p_at.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_at.add_argument("--name", default="terrain", help="Base name for the written files (default: terrain)")
    p_at.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_at.add_argument("--layout", default="blob16", choices=["blob16", "blob47"],
                      help="blob16: 16 tiles, 4-neighbor; blob47: 47 tiles with inner corners (default: blob16)")
    p_at.add_argument("--formats", default="godot,tiled",
                      help="Comma-separated outputs besides the PNG sheet and its JSON: godot, tiled (default: both)")
    p_at.add_argument("--godot-res-prefix", default=None, metavar="PREFIX", help=GODOT_PREFIX_HELP)
    p_at.add_argument("--border-px", type=int, default=2, metavar="PX",
                      help="Edge border thickness of the blob tiles in pixels (default: 2)")
    p_at.add_argument("--style", default="auto", choices=list(EDGE_STYLES),
                      help="Edge style: grass (blade overhang and cast shadow), dirt (crumbling), water (foam line, 2 "
                      "frames), curb (cobble curb stones), organic, masonry (brick), plain (default: auto, from the "
                      "kind)")
    p_at.add_argument("--view", default=None, choices=list(VIEWS),
                      help="top: edges on all sides; side: a platformer ground with a lip on top (default: side for "
                      "ground_top/ground_fill, else top)")
    p_at.add_argument("--outline-color", default="dark", choices=list(OUTLINE_COLORS),
                      help="Edge contour: dark (the terrain's darkest color) or black (#000000) (default: dark)")
    p_at.add_argument("--size", default=None, metavar="WxH",
                      help=f"Tile size for a tile kind, each side 1..{MAX_CANVAS_SIDE} (default: the kind's size)")
    p_at.add_argument("--variant", type=int, default=0, metavar="N",
                      help="Which terrain variant the interior tiles use (default: 0)")
    p_at.add_argument("--interior-variants", type=_positive_int, default=None, metavar="N",
                      help="Tile kinds: interchangeable interior tiles the sheet carries, scattered by Godot and "
                      "Tiled with the variants' weights (default: 8 weighted calm / light / feature variants for "
                      "organic terrain such as grass, dirt and water; else 2 for blob47, 1 for blob16)")
    p_at.add_argument("--no-physics", dest="physics", action="store_false",
                      help="Godot: no physics layer / collision polygons in the TileSet")
    p_at.add_argument("--occluders", action="store_true", help="Godot: also add a light-occlusion layer")

    # mode8 aseprite
    p_ase = cmd(sub, "aseprite", "Import or export .aseprite files",
                "Import or export Aseprite (.ase/.aseprite) files.")
    ase_sub = p_ase.add_subparsers(dest="ase_cmd", required=True, metavar="<action>")
    p_ase_exp = cmd(ase_sub, "export", "Write PNG frames or a project asset into an .aseprite file",
                    "Write PNG frame(s) or directory into an .aseprite file, or a project asset "
                    "(--project-root/--asset, --layered for its layer stack).", "aseprite export")
    p_ase_exp.add_argument("inputs", nargs="*", help="Directory of PNGs or explicit frame PNG paths")
    p_ase_exp.add_argument("--project-root", default=None, metavar="DIR",
                           help="Project root (with --asset: export a project asset)")
    p_ase_exp.add_argument("--asset", default=None, help="Project asset name (assets/<name>/)")
    p_ase_exp.add_argument("--layered", action="store_true",
                           help="With --project-root/--asset: write the asset's layer stack as real Aseprite "
                           "layers")
    p_ase_exp.add_argument("--out", required=True, metavar="ASEPRITE", help="Output .aseprite path")
    p_ase_exp.add_argument("--fps", type=int, default=8, help=f"Frame rate, 1..{MAX_FPS} (default: 8)")
    p_ase_exp.add_argument("--palette", default=None, help="Palette to embed (path or bundled name)")
    p_ase_exp.add_argument("--color-depth", type=int, default=32, choices=[8, 32],
                           help="Aseprite color depth: 32 (RGBA, default) or 8 (indexed)")
    p_ase_imp = cmd(ase_sub, "import", "Extract frames from an .aseprite file to PNGs",
                    "Extract frames from an .ase/.aseprite file to PNGs (tags become animations).", "aseprite import")
    p_ase_imp.add_argument("source", help="Input .ase or .aseprite path")
    p_ase_imp.add_argument("--out-dir", required=True, metavar="DIR", help="Directory for the frame PNGs")
    p_ase_imp.add_argument("--prefix", default=None, help="Frame file name prefix (default: the source file name)")

    # mode8 lint
    p_l = cmd(sub, "lint", "Check a sprite (alpha, size, palette, shape); --fix repairs",
              "Lint a sprite for binary alpha, size, palette, colors and facing, with its pose match against a "
              "draft; --art-type adds the measured quality-bar rules, --quality the advisory pixel-art checks, "
              "and --fix repairs what it can.")
    p_l.add_argument("sprite", help="Sprite PNG to check")
    p_l.add_argument("--size", default=None, metavar="WxH", help="Expected WxH (default: not checked)")
    p_l.add_argument("--palette", default=None,
                     help=PALETTE_HELP.replace("Palette:", "Palette every pixel must come from:"))
    p_l.add_argument("--draft", default=None, metavar="PNG",
                     help="Draft PNG to compare the silhouette against (reported as pose_match)")
    p_l.add_argument("--min-pose-match", type=float, default=None, metavar="R",
                     help="Fail when the silhouette matches --draft less than this, 0..1 (default: advisory only)")
    p_l.add_argument("--art-type", default=None, choices=list(GATE_PROFILES), metavar="TYPE",
                     help="Also apply the quality-bar rules of this art type (grid, orphan_ratio, color_budget, "
                     "key_residue, frame_border, double_outline, subject_fill ...): " + ", ".join(GATE_PROFILES))
    p_l.add_argument("--dither-ok", action="store_true",
                     help="With --art-type: an ordered-dither pattern is intended (skip the dither rule)")
    p_l.add_argument("--max-colors", type=int, default=None, metavar="N", help="Maximum distinct colors")
    p_l.add_argument("--check-interior-black", action="store_true", help="Fail if #000000 appears inside sprite interior")
    p_l.add_argument("--no-allow-outline-black", dest="allow_outline_black", action="store_false",
                     help="Disallow #000000 even on outer outline")
    p_l.add_argument("--fix", action="store_true", help="Auto-fix alpha, stray islands, and off-palette pixels")
    p_l.add_argument("--out", default=None, metavar="PNG", help="Output path for --fix (defaults to overwriting sprite)")
    p_l.add_argument("--metric", default="redmean", choices=list(METRICS),
                     help="Color distance --fix snaps with (default: redmean, as Studio's Auto-fix)")
    _add_quality_args(p_l)

    # mode8 pixelize
    p_p = cmd(sub, "pixelize", "Snap any image onto a pixel grid and palette",
              "Pixelize an image on its own pixel grid (the pipeline mode8 gen uses): detect the grid, resample "
              "one color per art pixel, key a background, cluster colors in OKLab (onto --palette, or an auto "
              "palette) and reduce to --size when the art is finer (never upsampled).")
    p_p.add_argument("source", help="Image to pixelize")
    p_p.add_argument("--out", required=True, metavar="PNG", help="Output PNG path")
    p_p.add_argument("--size", default=None, metavar="WxH",
                     help=f"Target WxH, each side 1..{MAX_CANVAS_SIDE} (default: the detected art-pixel grid)")
    p_p.add_argument("--palette", default=None, help=PALETTE_HELP.replace("(default inside a project",
                                                                          "(default: an auto palette; inside a project"))
    p_p.add_argument("--colors", type=_positive_int, default=None, metavar="N",
                     help="Color clusters: the auto palette's size, or with --palette how many clusters map onto it "
                     "(default: 16)")
    p_p.add_argument("--bg", default=None, choices=["transparent"],
                     help="transparent: key the background (measured on the image border) to alpha (default: keep "
                     "the image's own transparency, if any)")
    p_p.add_argument("--metric", default="oklab", choices=list(METRICS),
                     help="Color distance for mapping clusters onto --palette (default: oklab)")
    p_p.add_argument("--dither", default="none", choices=list(DITHERS),
                     help="Ordered dither, applied only on smooth gradients (default: none)")
    p_p.add_argument("--preview", type=int, default=0, metavar="ZOOM",
                     help="Also write a nearest-neighbor preview at this integer zoom (default: 0, none)")
    p_p.add_argument("--no-despill", dest="despill", action="store_false",
                     help="With --bg transparent: keep key-blended edge pixels (skip edge despill, as gen)")

    # mode8 export
    p_e = cmd(sub, "export", "Atlas, Godot, GIF, Pixi, Phaser, Unity ... from frames",
              "Export sprite frames into a packed atlas + JSON, Godot SpriteFrames and a GIF preview, plus any "
              "engine format (--formats). Inside a project, `mode8 export ASSET` exports that asset: its frames, "
              "recorded animation timing and edited boxes, into godot/art/ASSET (a Godot starter) or exports/ASSET.")
    p_e.add_argument("inputs", nargs="+", metavar="INPUT",
                     help="Directory of PNGs or explicit frame PNG paths; inside a project, or an asset name")
    p_e.add_argument("--out-dir", default=None, metavar="DIR",
                     help="Output directory (required, except for a project asset: godot/art/ASSET in a Godot "
                     "starter, else exports/ASSET)")
    p_e.add_argument("--name", default=None,
                     help="Base name for exported files (default: sprite; a project asset: its name)")
    p_e.add_argument("--formats", default=None, help=_export_format_help())
    p_e.add_argument("--palette", default=None,
                     help="Palette path or bundled name for the engine formats (indexed: the exact color table; "
                     "default inside a project: mode8.toml default_palette)")
    p_e.add_argument("--pixels-per-unit", type=_positive_int, default=None, metavar="N",
                     help=f"Engine option pixels_per_unit for unity, 1..{MAX_PIXELS_PER_UNIT} (default: 16)")
    p_e.add_argument("--guid-namespace", default=None, metavar="NAME",
                     help="Engine option guid_namespace for unity: seeds the .meta GUIDs so exports from different "
                     "projects do not collide (default: none)")
    p_e.add_argument("--fps", type=int, default=8, help=f"Frame rate, 1..{MAX_FPS} (default: 8)")
    p_e.add_argument("--animations", default=None, metavar="FILE",
                     help="JSON animations {anim: {frames, fps, loop}} or a Mode 8 asset sidecar "
                     "(assets/<name>/master.m8.json: its recorded frames.animations, the timing Studio uses); "
                     "default: inferred from the frame names")
    p_e.add_argument("--gif-scale", type=int, default=4, metavar="N", help=f"GIF upscale, 1..{MAX_SCALE} (default: 4)")
    p_e.add_argument("--gif-transparent", action="store_true",
                     help="GIFs keep the sprite's transparency (default: a solid backdrop)")
    p_e.add_argument("--godot-res-prefix", default=None, metavar="PREFIX", help=GODOT_PREFIX_HELP)
    p_e.add_argument("--padding", type=int, default=1, metavar="PX",
                     help=f"Atlas frame padding in pixels, 0..{MAX_PADDING} (default: 1)")
    p_e.add_argument("--extrude", type=int, default=0, metavar="PX",
                     help=f"Repeat each frame's edge pixels this far around it in the atlas, 0..{MAX_EXTRUDE}, so "
                     "filtering or rounding never samples a neighbour (default: 0)")
    p_e.add_argument("--power-of-two", action="store_true",
                     help="Round the atlas sides up to powers of two (default: the tightest size)")
    p_e.add_argument("--parts", default=None, metavar="PNG",
                     help="Indexed part map PNG (refines boxes and lighting maps)")
    p_e.add_argument("--master", default=None, metavar="PNG", help="Master sprite PNG the part map was painted on")
    p_e.add_argument("--facing", default=None, choices=["left", "right"], help="Sprite facing for godot_scene boxes")
    p_e.add_argument("--scene-kind", default="auto", choices=list(SCENE_KINDS),
                     help="godot_scene root: character (CharacterBody2D, body fitted to the feet), static "
                     "(StaticBody2D) or sprite (no physics) (default: auto, from the animations)")
    p_e.add_argument("--no-actor-script", dest="actor_script", action="store_false",
                     help="godot_scene character: do not write or attach mode8_actor.gd")
    p_e.add_argument("--box-overrides", default=None, metavar="JSON",
                     help="godot_scene: hand-edited hurt/hit/body boxes (a Studio boxes.json, mode8.boxes/1) over "
                     "the computed ones (default: computed; a project asset: its assets/ASSET/boxes.json)")
    _add_normal_args(p_e, "Normal-map ")
    _add_emissive_args(p_e)
    _regroup(p_e, {
        "engine options": ["--palette", "--pixels-per-unit", "--guid-namespace", "--godot-res-prefix"],
        "animation and atlas": ["--fps", "--animations", "--gif-scale", "--gif-transparent", "--padding",
                                "--extrude", "--power-of-two"],
        "gameplay boxes and lighting maps (godot_scene, normal, emission)": [
            "--parts", "--master", "--facing", "--scene-kind", "--no-actor-script", "--box-overrides", "--bevel",
            "--relief",
            "--strength", "--levels", "--emissive", "--emissive-min-chroma", "--emissive-min-lightness",
            "--emissive-exclude"],
    })

    # mode8 ui
    p_ui = cmd(sub, "ui", "9-slice UI kit (dialogs, buttons, bars) + Godot theme",
               "Generate a palette-locked 9-slice UI kit (dialog boxes, panels, buttons, slots, health bars, "
               "checkboxes, sliders, tabs, tooltips, a cursor) with readable label colors, + JSON metadata + Godot "
               "StyleBoxTexture/Theme .tres.")
    p_ui.add_argument("kinds", nargs="*", default=argparse.SUPPRESS, metavar="KINDS", action=_PositionalKinds,
                      help="Optional positional alias for --kinds (e.g. mode8 ui dialog_box --out-dir ui)")
    p_ui.add_argument("--kinds", default="all", action=_FlagKinds,
                      help=f"Comma-separated UI kinds or 'all' (default): "
                      f"{', '.join(UI_KINDS)}; button emits every state and health_bar its frame and fill. "
                      "With --source, name the single piece key instead, e.g. panel or button_hover")
    p_ui.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_ui.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_ui.add_argument("--style", default=None, choices=list(UI_STYLES),
                      help="Generated kit style (default: bevel; not used with --source)")
    p_ui.add_argument("--name", default="ui", help="Base name for the written files (default: ui)")
    p_ui.add_argument("--formats", default=",".join(UI_FORMATS),
                      help=f"Comma-separated outputs: {','.join(UI_FORMATS)} (default: all)")
    p_ui.add_argument("--size", default=None, metavar="WxH",
                      help=f"Optional WxH override for every requested kind, each side 1..{UI_MAX_SIDE} "
                      "(not used with --source)")
    p_ui.add_argument("--source", default=None, metavar="PNG",
                      help="Re-export a hand-edited piece PNG instead of generating (needs --margins)")
    p_ui.add_argument("--margins", type=_parse_margins, default=None, metavar="L,T,R,B",
                      help="9-slice margins for --source, e.g. 4,4,4,4")
    p_ui.add_argument("--sheet", default=None, metavar="PNG", help="Optional labeled contact sheet PNG")
    p_ui.add_argument("--godot-res-prefix", default=None, metavar="PREFIX", help=GODOT_PREFIX_HELP)
    p_ui.add_argument("--font", default="builtin", metavar="FONT",
                      help="Theme font: builtin (writes <name>_font.png/.fnt, a white tint mask the theme colors), "
                      "none, or a BMFont .fnt path to wire in (default: builtin)")
    p_ui.add_argument("--materials", default=None, metavar="SLOT=MATERIAL,...",
                      help=f"Override the style's material ramps per slot ({', '.join(MATERIAL_SLOTS)}), e.g. "
                      "body=stone,accent=gold,bar=foliage (materials: mode8 list materials)")
    p_ui.add_argument("--studs", action="store_true",
                      help="bevel style: add the corner stud plates to dialogs and panels (default: plain corners)")
    p_ui.add_argument("--outline-black", action="store_true",
                      help="Draw the outer contour in #000000 (default: the palette's darkest color)")
    p_ui.add_argument("--preview", default=None, metavar="PNG",
                      help="Also render a mock screen of the kit (dialog, buttons, checkbox, slider, tabs, tooltip, "
                      "with text) to this PNG, with measured label centring and contrast in the report")
    p_ui.add_argument("--preview-scale", type=_positive_int, default=3, metavar="N",
                      help=f"With --preview: integer zoom, 1..{MAX_SCALE} (default: 3)")

    # mode8 font
    p_fn = cmd(sub, "font", "Bitmap font: BMFont .fnt + PNG atlas",
               "Export the built-in 5x9 pixel font (7 px caps, 2 px descenders, proportional, kerned, Latin-1) as an "
               "AngelCode BMFont .fnt + PNG atlas + JSON.")
    p_fn.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_fn.add_argument("--name", default="font", help="Base name for the written files (default: font)")
    p_fn.add_argument("--color", default="#ffffff", help="Glyph color #rrggbb (default: #ffffff)")
    p_fn.add_argument("--outline", default=None, metavar="#RRGGBB", help="Optional 1px (x scale) outline color #rrggbb")
    p_fn.add_argument("--shadow", default=None, metavar="#RRGGBB", help="Optional drop-shadow color #rrggbb")
    p_fn.add_argument("--scale", type=_positive_int, default=1, metavar="N",
                      help=f"Integer scale 1..{MAX_EXPORT_SCALE} (default: 1)")
    p_fn.add_argument("--mono", action="store_true",
                      help="Monospaced: every glyph advances the same width (default: proportional, tabular digits)")
    p_fn.add_argument("--charset", default="latin1", choices=list(FONT_CHARSETS),
                      help="Glyphs to export: latin1 (ASCII plus the Latin-1 letters and signs, 191 glyphs) or ascii "
                      "(95) (default: latin1)")
    p_fn.add_argument("--no-kern", dest="kern", action="store_false",
                      help="Write no kerning pairs (default: kerned pairs such as AV, To, Yo in the .fnt)")
    p_fn.add_argument("--formats", default=",".join(FONT_EXPORT_FORMATS),
                      help=f"Comma-separated outputs: {','.join(FONT_EXPORT_FORMATS)} (default: all)")

    # mode8 import
    p_imp = cmd(sub, "import", "Bring a sheet, PNG folder or .aseprite into a project",
                "Import a sprite sheet/strip PNG, a directory of PNG frames, or an .ase/.aseprite file as a Mode 8 "
                "project asset.")
    p_imp.add_argument("source", help="Sprite sheet PNG, directory of frame PNGs, or .ase/.aseprite file")
    p_imp.add_argument("--project-root", default=None, metavar="DIR",
                       help="Project root (default: the project the current directory is in, else . -- "
                       "auto-initialized if needed)")
    p_imp.add_argument("--name", required=True, help="Asset name (assets/<name>/)")
    p_imp.add_argument("--cell-size", type=_parse_size, default=None, metavar="WxH", help="Sheet cell size WxH")
    p_imp.add_argument("--cols", type=_positive_int, default=None, metavar="N", help="Sheet grid columns")
    p_imp.add_argument("--rows", type=_positive_int, default=None, metavar="N", help="Sheet grid rows")
    p_imp.add_argument("--margin", type=int, default=0, metavar="PX", help="Sheet border margin in pixels")
    p_imp.add_argument("--spacing", type=int, default=0, metavar="PX", help="Pixels between sheet cells")
    p_imp.add_argument("--keep-empty", action="store_true", help="Keep fully transparent sheet cells")
    p_imp.add_argument("--frame-names", default=None, metavar="NAMES",
                       help="Comma-separated frame names, one per imported frame")
    p_imp.add_argument("--palette", default=None,
                       help="Existing project/bundled palette name; otherwise palettes/<palette or name>.gpl is "
                       "extracted from the art")
    p_imp.add_argument("--master-frame", default=None, metavar="FRAME",
                       help="Frame to use as master (default: idle, else first)")
    p_imp.add_argument("--fps", type=int, default=8, help="Animation fps for PNG sources (Aseprite uses its own)")
    p_imp.add_argument("--art-type", default=None, choices=ART_TYPE_ORDER, metavar="TYPE",
                       help="Art-type profile to record: " + ", ".join(ART_TYPE_ORDER))
    p_imp.add_argument("--layers", default="flatten", choices=["keep", "flatten"],
                       help="Aseprite sources: keep the master frame's layers as the asset's layer stack, or "
                       "flatten to composited pixels (default: flatten)")

    # mode8 maps
    p_maps = cmd(sub, "maps", "Normal + emission maps for 2D lighting",
                 "Generate 2D lighting maps (normal map + emission) for sprite frames.")
    p_maps.add_argument("inputs", nargs="+", help="Sprite PNG(s) or directories of PNGs")
    p_maps.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_maps.add_argument("--parts", default=None, metavar="PNG", help="Indexed part map PNG")
    _add_normal_args(p_maps, "")
    _add_emissive_args(p_maps)
    p_maps.add_argument("--name", default=None,
                        help="Base name for the written files: <name>_n.png / <name>_e.png for a single sprite, "
                        "<name>_<stem>_n.png / _e.png per sprite when the inputs hold several (default: <stem>)")

    # mode8 recolor
    p_rc = cmd(sub, "recolor", "Palette swaps and a Godot palette shader",
               "Palette-swap sprites deterministically and/or export a Godot palette shader.")
    p_rc.add_argument("inputs", nargs="+", help="Sprite PNG(s) or directories of PNGs")
    p_rc.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_rc.add_argument("--source-palette", default=None, metavar="PALETTE",
                      help="Source palette (default: the sprites' own opaque non-black colors)")
    p_rc.add_argument("--target-palette", default=None, metavar="PALETTE", help="Target palette path or bundled name")
    p_rc.add_argument("--color-map", default=None, metavar="JSON", help='JSON color map file {"#rrggbb": "#rrggbb"}')
    p_rc.add_argument("--shader", action="store_true",
                      help="Also write a Godot 4 palette-swap shader + lookup texture + ShaderMaterial")
    p_rc.add_argument("--variants", default=None,
                      help="Comma-separated name=palette pairs for --shader (default: the --target-palette)")
    p_rc.add_argument("--name", default="sprite", help="Base name for --shader exports (default: sprite)")
    p_rc.add_argument("--godot-res-prefix", default=None, metavar="PREFIX", help=GODOT_PREFIX_HELP)

    # mode8 fx
    p_fx = cmd(sub, "fx", "Palette-locked effect frames (hits, sparkles, smoke)",
               "Generate deterministic palette-locked effect frames: sprite-derived effects (hitflash, dissolve ... "
               "need --source) or standalone ones (explosion, sparkle, smoke_puff ...), with per-frame timing in "
               "<prefix or fx>.anim.json for mode8 export.")
    p_fx.add_argument("kinds", nargs="*", default=argparse.SUPPRESS, metavar="KINDS", action=_PositionalKinds,
                      help="Effect kind(s) (positional alias for --kinds, e.g. mode8 fx explosion --out-dir fx)")
    p_fx.add_argument("--kinds", default=None, action=_FlagKinds,
                      help=f"Comma-separated effects: {', '.join(FX_KINDS)}")
    p_fx.add_argument("--out-dir", required=True, metavar="DIR", help="Output directory")
    p_fx.add_argument("--source", default=None, metavar="PNG",
                      help="Master sprite PNG (required for sprite-derived effects)")
    p_fx.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_fx.add_argument("--frame-count", type=_positive_int, default=None, metavar="N",
                      help=f"Frames per effect, 1..{FX_MAX_FRAMES} (default: 8 for standalone effects, 6 for "
                      "sprite effects)")
    p_fx.add_argument("--outline", default="ramp", choices=list(FX_OUTLINES),
                      help="Standalone effects' contour: ramp (the effect's darkest ramp tone), black (#000000) or "
                      "none (default: ramp)")
    p_fx.add_argument("--size", default=None, metavar="WxH", help="WxH canvas for standalone effects")
    p_fx.add_argument("--seed", type=int, default=0, help="Random seed for standalone effects (default: 0)")
    p_fx.add_argument("--prefix", default=None,
                      help="Frame file name prefix, put before the effect name: <prefix>_<effect>_00.png (default: "
                      "none, <effect>_00.png)")
    p_fx.add_argument("--sheet", default=None, metavar="PNG", help="Optional zoomed contact sheet PNG")
    _add_sheet_cols(p_fx)

    # mode8 compose
    p_cmp = cmd(sub, "compose", "Composite VN cutscenes and isometric tactics maps (CPU)",
                "Deterministically composite multi-layer pixel-art scenes on CPU with exact pixel-grid layout, "
                "word-wrapped bitmap text, depth sorting, and palette locking.")
    cmp_sub = p_cmp.add_subparsers(dest="compose_cmd", required=True, metavar="<kind>")

    p_cvn = cmp_sub.add_parser(
        "vn",
        help="Visual novel / PC-98 cutscene: backdrop + bust + dialog box + wrapped text",
        description="Composite a backdrop, optional transparent character bust (auto-clipped at the dialog box), "
        "9-slice UI dialog box, and pixel-measured word-wrapped dialogue into one palette-locked PNG.",
        epilog=_epilog("compose vn"),
    )
    p_cvn.add_argument("backdrop", metavar="BACKDROP", help="Backdrop scene PNG (sets the canvas size)")
    p_cvn.add_argument("--out", required=True, metavar="PNG", help="Output scene PNG path")
    p_cvn.add_argument("--bust", default=None, metavar="PNG", help="Optional transparent character bust PNG")
    p_cvn.add_argument("--bust-align", default="right", choices=list(BUST_ALIGNS),
                       help="Bust horizontal alignment: left, center, or right (default: right)")
    p_cvn.add_argument("--bust-offset", type=_parse_offset, default=(0, 0), metavar="X,Y",
                       help="Fine pixel nudge for the bust as X,Y (default: 0,0)")
    p_cvn.add_argument("--box", default=None, metavar="PNG",
                       help="Optional pre-generated dialog box PNG (stretched via 9-slice; default: auto-generated)")
    p_cvn.add_argument("--box-height", type=_positive_int, default=None, metavar="PX",
                       help="Dialog box height in pixels (default: ~27.5%% of canvas height)")
    p_cvn.add_argument("--box-margin", type=int, default=4, metavar="PX",
                       help="Outer margin around the dialog box in pixels (default: 4)")
    p_cvn.add_argument("--ui-style", default="pc98", choices=list(UI_STYLES),
                       help="UI kit style when auto-generating the dialog box (default: pc98)")
    p_cvn.add_argument("--speaker", default=None, help="Optional speaker name rendered at the top of the dialog box")
    p_cvn.add_argument("--text", default=None, help="Dialogue text (auto word-wrapped to the dialog box width)")
    p_cvn.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_cvn.add_argument("--no-clip-bust", dest="clip_bust", action="store_false", default=True,
                       help="Allow bust pixels below the dialog box bottom edge (default: clipped cleanly)")
    p_cvn.add_argument("--preview", type=int, default=0, metavar="ZOOM",
                       help="Also write a nearest-neighbor preview at this integer zoom (default: 0, none)")

    p_ciso = cmp_sub.add_parser(
        "iso",
        help="Isometric tactics map: staggered 2:1 tiles, stepped cliffs, units, and HUD",
        description="Composite a stepped-elevation isometric tactics scene from a compact JSON spec on CPU: "
        "exact diamond staggering, elevation cliff stacking, back-to-front depth sort, inline faction recoloring, "
        "and auto-fitted HUD panels.",
        epilog=_epilog(
            "compose iso",
            'Spec JSON shape (omit tile_size/origin to auto-match & center):\n'
            '  {\n'
            '    "size": [320, 180], "palette": "isometric_terracotta", "step_height": 8,\n'
            '    "tiles": {"G": "kind:iso_grass", "S": "kind:iso_paving", "W": "kind:iso_tile"},\n'
            '    "grid": [["S:2", "S:2", "G:1"], ["S:2", "G:1", "G:0"], ["G:1", "G:0", "W:0"]],\n'
            '    "props": [{"image": "kind:iso_tree", "col": 0, "row": 2}],\n'
            '    "units": [{"image": "hero.png", "col": 1, "row": 1, "facing": "right"},\n'
            '              {"image": "slime.png", "col": 2, "row": 1, "recolor": {"target_palette": "nes_crimson_hero"}}],\n'
            '    "hud": [{"kind": "panel", "pos": "top_left", "text": "PLAYER PHASE\\nTURN 3"},\n'
            '            {"kind": "panel", "pos": "bottom_left", "text": "SIR ALDEN LV7", "hp": [24, 30]}]\n'
            '  }',
        ),
    )
    p_ciso.add_argument("spec", metavar="JSON", help="Isometric scene JSON spec file")
    p_ciso.add_argument("--out", required=True, metavar="PNG", help="Output scene PNG path")
    p_ciso.add_argument("--palette", default=None, help=PALETTE_HELP)
    p_ciso.add_argument("--preview", type=int, default=0, metavar="ZOOM",
                        help="Also write a nearest-neighbor preview at this integer zoom (default: 0, none)")

    # mode8 doctor
    p_doc = cmd(sub, "doctor", "Check ComfyUI, models, extras; says how to fix",
                "Check the local AI setup (ComfyUI reachability, required nodes and installed models per preset) "
                "and the environment (Python, extras). Every problem comes with the command that fixes it.")
    _add_comfy_url(p_doc)
    p_doc.add_argument("--preset", default="all", choices=["all", *PRESETS],
                       help="Preset to check (default: all)")

    # mode8 setup
    p_set = cmd(sub, "setup", "Download the AI models into a ComfyUI install",
                "Download the Apache-2.0 models a preset needs into a ComfyUI directory (auto-detected if "
                "--comfy-dir is omitted), with progress, sizes and resume of interrupted downloads.")
    p_set.add_argument("--comfy-dir", default=None, metavar="DIR",
                       help="Path to local ComfyUI installation directory (auto-detected from running ComfyUI, "
                            "MODE8_COMFY_DIR, or standard OS folders if omitted)")
    p_set.add_argument("--preset", default="kleinedit", choices=[*PRESETS, "all"],
                       help="Preset whose models to download (default: kleinedit, the default gen preset)")
    p_set.add_argument("--dry-run", action="store_true", help="Print planned downloads without downloading files")

    # mode8 skill
    from .skill import MCP_CONFIG_TARGETS, SKILL_TARGETS

    p_sk = cmd(sub, "skill", "Install the bundled agent skill or print MCP client setup",
               "Inspect or install the bundled SKILL.md + reference guides for coding agents (Claude Code, Codex, "
               "Cursor, OpenCode, Pi) without cloning the repo, or print copy-pasteable MCP server config.")
    p_sk.add_argument("--install", default=None, choices=list(SKILL_TARGETS), metavar="TARGET",
                      help=f"Install the bundled skill for TARGET ({', '.join(SKILL_TARGETS)})")
    p_sk.add_argument("--dir", default=".", metavar="DIR",
                      help="Target project directory for --install (default: current directory)")
    p_sk.add_argument("--global", dest="global_install", action="store_true",
                      help="Install into the user's global agent skills folder instead of --dir")
    p_sk.add_argument("--mcp-config", default=None, choices=list(MCP_CONFIG_TARGETS), metavar="TARGET",
                      help=f"Print copy-pasteable MCP client setup ({', '.join(MCP_CONFIG_TARGETS)})")
    p_sk.add_argument("--print", dest="print_skill", action="store_true",
                      help="Print the full bundled SKILL.md text")

    # mode8 verify
    p_v = cmd(sub, "verify", "Check exported assets and animation stability",
              "Verify exported sprite assets (lint every PNG), animation stability (--check-anim) and an optional "
              "headless Godot render probe.")
    p_v.add_argument("--assets-dir", default=None, metavar="DIR", help="Directory of exported pixel-art PNGs")
    p_v.add_argument("--palette", default=None, help=PALETTE_HELP.replace("Palette:", "Master palette:"))
    p_v.add_argument("--check-interior-black", action="store_true",
                     help="Fail a sprite that has #000000 inside its interior")
    p_v.add_argument("--exclude", default=None, help="Comma-separated filename globs to exclude (e.g. '*_sheet.png,*_atlas.png')")
    p_v.add_argument("--godot-project", default=None, metavar="DIR",
                     help="Optional Godot 4 project directory for live probe")
    p_v.add_argument("--probe-scene", default=None, metavar="SCENE",
                     help="Optional Godot probe scene (must emit 'SYNC_CHECK dx=<float>')")
    p_v.add_argument("--max-dx", type=float, default=2.5, help="Max allowed sprite-to-actor drift in pixels")
    p_v.add_argument("--godot-bin", default=None, metavar="PATH", help="Godot 4 binary (default: GODOT_BIN or 'godot')")
    p_v.add_argument("--check-anim", action="store_true",
                     help="Check animation frame stability per frame subdirectory")
    p_v.add_argument("--max-foot-drift", type=int, default=None, metavar="PX",
                     help="With --check-anim: max allowed foot-line drift in pixels (default: scaled with the "
                     "frame height, 2 px up to 36 px tall)")
    p_v.add_argument("--max-bbox-jitter", type=int, default=None, metavar="PX",
                     help="With --check-anim: max allowed bbox size/center jitter in pixels (default: scaled with "
                     "the frame height, 4 px up to 36 px tall)")
    p_v.add_argument("--include-root", action="store_true",
                     help="With --check-anim: also treat loose PNGs directly in --assets-dir as one animation")
    p_v.add_argument("--render-scene", default=None, metavar="SCENE",
                     help="With --godot-project: render this scene (res://...tscn) headless and check the frame")
    p_v.add_argument("--render-golden", default=None, metavar="PNG",
                     help="With --render-scene: compare the rendered frame against this PNG")
    p_v.add_argument("--render-frame", type=int, default=30, metavar="N",
                     help="With --render-scene: the frame to capture, at 60 fps (default: 30)")
    p_v.add_argument("--render-max-diff", type=int, default=0, metavar="PX",
                     help="With --render-golden: pixels allowed to differ (default: 0)")
    _add_quality_args(p_v)

    # mode8 layers
    p_ly = cmd(sub, "layers", "Edit an asset's layer stack (journaled, undoable)",
               "Inspect and edit a project asset's layer stack. Every edit is one journal entry, undoable from "
               "Studio or MCP.")
    ly_common = argparse.ArgumentParser(add_help=False)
    ly_common.add_argument("--project-root", default=None, metavar="DIR",
                           help="Project root (default: the project the current directory is in)")
    ly_common.add_argument("--asset", required=True, help="Asset name (assets/<name>/)")
    ly_common.add_argument("--expected-sha256", default=None, metavar="SHA",
                           help="Refuse the edit (ConflictError) unless master.png still has this SHA-256")
    ly_common.add_argument("--actor", default=_DEFAULT_ACTOR, choices=list(ACTORS),
                           help="Journal actor (default: cli)")
    ly_sub = p_ly.add_subparsers(dest="layers_cmd", required=True, metavar="<action>")

    def ly(name: str, summary: str):
        return ly_sub.add_parser(name, parents=[ly_common], help=summary, description=summary + ".",
                                 epilog=_epilog(f"layers {name}"))

    ly("list", "Print the layer stack (bottom -> top) and master SHA-256")
    ly_add = ly("add", "Add a layer (blank unless --image-path); a flat asset becomes a stack first")
    ly_add.add_argument("--image-path", default=None, metavar="PNG",
                        help="Layer PNG (canvas size); default: blank transparent layer")
    ly_add.add_argument("--name", default=None, help="Layer display name")
    ly_add.add_argument("--layer-id", default=None, metavar="ID", help="Layer id (default: auto layer-N)")
    ly_add.add_argument("--opacity", type=int, default=255, help="Opacity 0..255 (default: 255)")
    ly_add_vis = ly_add.add_mutually_exclusive_group()
    ly_add_vis.add_argument("--visible", dest="visible", action="store_const", const=True, default=True,
                            help="Add the layer visible (default)")
    ly_add_vis.add_argument("--hidden", dest="visible", action="store_const", const=False,
                            help="Add the layer hidden")
    ly_add.add_argument("--position", default="top", metavar="POSITION",
                        help="Where to insert: top (default), bottom, above:<id> or below:<id>")
    ly_set = ly("set", "Change a layer's pixels and/or properties")
    ly_set.add_argument("--layer-id", required=True, metavar="ID", help="Layer id")
    ly_set.add_argument("--name", default=None, help="New display name")
    ly_set.add_argument("--opacity", type=int, default=None, help="New opacity 0..255")
    ly_vis = ly_set.add_mutually_exclusive_group()
    ly_vis.add_argument("--visible", dest="visible", action="store_const", const=True, default=None,
                        help="Show the layer")
    ly_vis.add_argument("--hidden", dest="visible", action="store_const", const=False, help="Hide the layer")
    ly_set.add_argument("--image-path", default=None, metavar="PNG",
                        help="Replace the layer's pixels with this PNG (canvas size)")
    ly_set.add_argument("--expected-layer-sha256", default=None, metavar="SHA",
                        help="Refuse the edit (ConflictError) unless the layer PNG still has this SHA-256")
    ly_rm = ly("delete", "Delete a layer (never the last one)")
    ly_rm.add_argument("--layer-id", required=True, metavar="ID", help="Layer id")
    ly_ord = ly("reorder", "Reorder the stack")
    ly_ord.add_argument("--order", required=True, metavar="IDS",
                        help="Comma-separated layer ids, bottom -> top (all of them)")
    ly_mg = ly("merge-down", "Merge a layer down into the layer below it")
    ly_mg.add_argument("--layer-id", required=True, metavar="ID", help="Layer id to merge down")
    ly("flatten", "Drop the layer stack, keeping the flattened master")

    # mode8 mcp
    cmd(sub, "mcp", "MCP server for coding agents (stdio)",
        "Run the Mode 8 stdio MCP server for coding agents (needs the mcp extra: pip install \"mode8[mcp]\").")

    # mode8 studio
    p_st = cmd(sub, "studio", "Pixel-art editor and AI workbench in your browser",
               "Launch the local Mode 8 Studio pixel-art editor & AI workbench GUI (needs the studio extra: pip "
               "install \"mode8[studio]\").")
    p_st.add_argument("directory", nargs="?", default=".", help="Project root directory (auto-initializes if needed)")
    p_st.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_st.add_argument("--port", type=int, default=8420, help="Port number 1..65535 (default: 8420)")
    p_st.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser")
    p_st.add_argument("--comfy-url", default=None, metavar="URL", help="Optional ComfyUI server URL override")
    p_st.add_argument("--allow-host", default=None, metavar="HOSTS",
                      help="Comma-separated extra Host header names/IPs to accept (e.g. a LAN hostname)")

    # mode8 schema
    from .schema import SECTIONS as SCHEMA_SECTIONS

    p_sc = cmd(sub, "schema", "Machine-readable contract (JSON)",
               "Print the machine-readable Mode 8 contract (CLI commands, MCP tools, exit codes, formats, project "
               "format, Studio routes, limits) as one JSON document.")
    p_sc.add_argument("--section", default=None, choices=list(SCHEMA_SECTIONS),
                      help="Print only this section (default: all)")

    _add_format_everywhere(ap)
    return ap


def _frame_paths(inputs: list[str]) -> dict[str, str]:
    """{frame name (file stem): PNG path} of directories of PNGs and/or explicit PNG paths, in order."""
    paths: list[pathlib.Path] = []
    for raw in inputs:
        p = pathlib.Path(raw)
        if p.is_dir():
            paths.extend(sorted(p.glob("*.png")))
        else:
            paths.append(p)
    if not paths:
        raise NotFoundError("no PNG frame files found")
    return {p.stem: str(p) for p in paths}


def _load_frame_dict(inputs: list[str]) -> dict[str, Image.Image]:
    frames: dict[str, Image.Image] = {}
    for stem, path in _frame_paths(inputs).items():
        with Image.open(path) as im:
            frames[stem] = im.convert("RGBA")
    return frames


def _parse_variants(spec: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in _parse_csv(spec) or []:
        name, sep, pal = item.partition("=")
        if not sep or not name.strip() or not pal.strip():
            raise InputError(f"--variants entries must be name=palette, got {item!r}", param="variants",
                             hint="e.g. --variants bone=nes_bone_knight,ember=nes_ember_beast")
        out[name.strip()] = _resolve_opt_palette(pal.strip(), "variants")
    return out


_HEX_RE = re.compile(r"#?([0-9a-fA-F]{6})")


def _hex_rgb(value: str | None, param: str) -> tuple[int, int, int] | None:
    """``#rrggbb`` -> (r, g, b); None stays None; anything else is an InputError naming `param`."""
    if value is None:
        return None
    m = _HEX_RE.fullmatch(str(value).strip())
    if not m:
        raise InputError(f"--{param.replace('_', '-')} must be a #rrggbb color, got {value!r}", param=param,
                         hint="e.g. #ff00ff")
    h = m.group(1)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def draft_pose(archetype: str, out: str, palette: str | None, size, pose: str | None) -> dict:
    """:func:`mode8.drafts.make_draft`; an unknown pose gets the archetype's close pose names as suggestions."""
    try:
        return make_draft(archetype, out, palette, size, **({"pose": pose} if pose is not None else {}))
    except InputError as exc:
        if exc.extra.get("param") == "pose" and pose is not None and "suggestions" not in exc.extra:
            from .drafts import ARCHETYPE_INFO

            poses = list((ARCHETYPE_INFO.get(archetype) or {}).get("poses") or [])
            exc.extra["suggestions"] = suggest(pose, poses)
            exc.extra.setdefault("hint", f"{archetype} poses: {', '.join(poses)}")
        raise


def _cmd_draft(args: argparse.Namespace) -> dict:
    """`mode8 draft ARCHETYPE --out P` or `mode8 draft --source IMAGE --size WxH --out P` (BC10)."""
    pal = _resolve_opt_palette(args.palette, project_default=True)
    size = _parse_size(args.size)
    if args.source is None:
        if args.archetype is None:
            raise InputError("mode8 draft needs an ARCHETYPE (or --source IMAGE)", param="archetype",
                             hint="all archetypes: mode8 list archetypes")
        extra = [flag for flag, value in (("--colors", args.colors), ("--key-color", args.key_color))
                 if value is not None]
        if extra:
            raise InputError(f"{', '.join(extra)} only apply with --source IMAGE", param=extra[0][2:].replace("-", "_"),
                             hint="drop " + ", ".join(extra))
        return draft_pose(args.archetype, args.out, pal, size, args.pose)
    if args.pose is not None:
        raise InputError("--pose applies to an ARCHETYPE, not to --source IMAGE", param="pose", hint="drop --pose")
    if args.archetype is not None:
        raise InputError(f"pass either an ARCHETYPE ({args.archetype}) or --source IMAGE, not both",
                         param="archetype", hint="drop the archetype to draft from the image")
    if size is None:
        raise InputError("--source needs --size WxH (the draft canvas)", param="size",
                         hint="e.g. --size 64x72 (the knight archetype's size)")
    return draft_from_image(args.source, args.out, size, palette_path=pal, colors=args.colors,
                            key_color=_hex_rgb(args.key_color, "key_color"))


def _ui_font_arg(value: str | None):
    """``--font builtin|none|PATH`` -> generate_ui's `font`."""
    if value is None or value == "builtin":
        return "builtin"
    if value.lower() == "none":
        return None
    require_file(value, "--font")
    return value


def _parse_materials(spec: str | None) -> dict | None:
    """``body=stone,accent=gold`` -> {"body": "stone", "accent": "gold"} (slots and names checked by mode8.ui)."""
    out: dict[str, str] = {}
    for item in _parse_csv(spec) or []:
        slot, sep, material = item.partition("=")
        if not sep or not slot.strip() or not material.strip():
            raise InputError(f"--materials entries must be slot=material, got {item!r}", param="materials",
                             hint=f"slots: {', '.join(MATERIAL_SLOTS)}; e.g. --materials body=stone,accent=gold")
        out[slot.strip()] = material.strip()
    return out or None


def _cmd_recolor(args: argparse.Namespace) -> int:
    validate_output_name(args.name, "--name")
    from_pal = _resolve_opt_palette(args.source_palette, "source_palette")
    to_pal = _resolve_opt_palette(args.target_palette, "target_palette")
    if not (to_pal or args.color_map or args.shader):
        raise InputError("mode8 recolor needs --target-palette PALETTE, --color-map MAP.json and/or --shader",
                         param="target_palette", hint="e.g. --target-palette nes_bone_knight (mode8 list palettes)")
    color_map = load_json_file(args.color_map, "--color-map file") if args.color_map else None
    res: dict = {}
    if to_pal or color_map is not None:
        res = recolor_sprites(args.inputs, args.out_dir, source_palette=from_pal, target_palette=to_pal,
                              color_map=color_map)
    if args.shader:
        variants = _parse_variants(args.variants)
        if not variants and to_pal:
            variants = {os.path.splitext(os.path.basename(to_pal))[0]: to_pal}
        if not variants:
            raise InputError("--shader needs --variants name=palette[,...] or a --target-palette", param="variants",
                             hint="e.g. --shader --variants bone=nes_bone_knight")
        src = from_pal or sprite_colors(collect_sprite_paths(args.inputs))
        # Inferred source colors are mapped by lightness, exactly as recolor_sprites maps the PNGs.
        res["shader"] = export_palette_shader(src, variants, args.out_dir, name=args.name,
                                              godot_res_prefix=args.godot_res_prefix, lightness_order=not from_pal)
    _emit(res)
    return OK


def _open_cli_project(root: str) -> Mode8Project:
    project = Mode8Project(root)
    project.load_config()  # FileNotFoundError when mode8.toml is missing
    return project


def _layer_image(project: Mode8Project, name: str, layer: dict) -> Image.Image:
    with Image.open(project.resolve_path(project._layers_rel(name, layer["file"]))) as im:
        return im.convert("RGBA")


def _aseprite_export_asset(args: argparse.Namespace, pal_list) -> dict:
    """`mode8 aseprite export --project-root DIR --asset NAME [--layered] --out FILE`."""
    if not args.project_root or not args.asset:
        raise InputError("exporting a project asset needs both --project-root DIR and --asset NAME",
                         param="asset" if args.project_root else "project_root")
    if args.inputs:
        raise InputError("pass either frame PNG inputs or --project-root/--asset, not both", param="inputs")
    project = _open_cli_project(args.project_root)
    with project._locked():
        layers = project.get_layers(args.asset)
        if args.layered:
            if layers is None:
                raise NotFoundError(f"asset {args.asset!r} has no layers; drop --layered to export its flat master",
                                    asset=args.asset)
            images = {layer["id"]: _layer_image(project, args.asset, layer) for layer in layers}
            res = write_aseprite_layers(args.out, layers, images, palette=pal_list, color_depth=args.color_depth)
        else:
            frames, anims = _asset_frames(project, args.asset)
            res = write_aseprite(args.out, frames, fps=args.fps, animations=anims, palette=pal_list,
                                 color_depth=args.color_depth)
    res = dict(res)
    res.update({"project_root": str(project.root), "asset": args.asset, "layered": layers is not None,
                "layer_count": len(layers) if layers else 0, "layers_exported": bool(args.layered)})
    return res




def _asset_frames(project: Mode8Project, name: str) -> tuple[dict[str, Image.Image], dict | None]:
    """A project asset's animation frames (``frames/*.png`` with the sidecar's recorded animations, ticks
    included) or, with no frames, ``{name: master}`` -- what an export of the asset writes."""
    adir = project.asset_dir(name)
    paths = sorted((adir / "frames").glob("*.png")) if (adir / "frames").is_dir() else []
    if not paths:
        with Image.open(adir / "master.png") as im:
            return {name: im.convert("RGBA")}, None
    frames = {}
    for fp in paths:
        with Image.open(fp) as im:
            frames[fp.stem] = im.convert("RGBA")
    anims = (project._read_sidecar(name).get("frames") or {}).get("animations") or None
    return frames, anims


def _load_png(path: str) -> Image.Image:
    require_file(path, "image")
    with Image.open(path) as im:
        im.seek(0)
        return im.convert("RGBA")


def _cmd_layers(args: argparse.Namespace) -> dict:
    """`mode8 layers list|add|set|delete|reorder|merge-down|flatten` (one journal entry per edit).

    Every edit report's ``action`` is the MCP ``mode8_project_edit_layers`` action / Studio vocabulary
    (``add``, ``set``, ``delete``, ``reorder``, ``merge_down``, ``flatten``).
    """
    from .project import sha256_file

    from .mcp_server import _position_index, _undo_flags

    project = _open_cli_project(_project_root_arg(args.project_root, required=True))
    name = args.asset
    action = args.layers_cmd.replace("-", "_")
    kw = {"expected_sha256": args.expected_sha256 or None, "actor": str(args.actor)}
    if action == "list":
        # --expected-sha256 / --actor are shared with the editing subcommands; `list` writes nothing, so a
        # given value would be silently ignored -- refuse it instead.
        for flag, dest, given in (("--expected-sha256", "expected_sha256", args.expected_sha256 is not None),
                                  ("--actor", "actor", args.actor is not _DEFAULT_ACTOR)):
            if given:
                raise InputError(f"mode8 layers list does not take {flag} (it only reads the layer stack; "
                                 "the flag applies to the editing subcommands)", param=dest)
        with project._locked():
            project._require_asset(name)
            layers = project.get_layers(name)
            sha = sha256_file(project.asset_dir(name) / "master.png")
        # The MCP mode8_project_layers / Studio GET .../layers shape.
        return {"ok": True, "asset": name, "layered": layers is not None, "layer_count": len(layers) if layers else 0,
                "layers": layers, "master_sha256": sha, **_undo_flags(project, name)}
    if action == "add":
        image = _load_png(args.image_path) if args.image_path else None
        with project._locked():
            index = _position_index(project.get_layers(name), args.position)
            res = project.add_layer(name, image=image, layer_name=args.name, layer_id=args.layer_id, index=index,
                                    visible=args.visible, opacity=args.opacity, **kw)
    elif action == "set":
        props = {"layer_name": args.name, "visible": args.visible, "opacity": args.opacity}
        has_props = any(v is not None for v in props.values())
        if args.image_path is None and not has_props:
            raise InputError("mode8 layers set needs --image-path and/or --name / --opacity / --visible / --hidden",
                             param="image_path")
        if args.name is not None:
            Mode8Project._check_layer_name(args.name)  # validate before any write
        if args.opacity is not None:
            Mode8Project._check_opacity(args.opacity)
        with project._locked():
            entries = []
            if args.image_path is not None:
                res = project.save_layer(name, args.layer_id, _load_png(args.image_path),
                                         expected_layer_sha256=args.expected_layer_sha256 or None, **kw)
                entries.append(res["entry_id"])
                kw["expected_sha256"] = None  # the master just changed under our own lock
            elif args.expected_layer_sha256:
                layers = project.get_layers(name)
                if layers is None:
                    raise NotFoundError(f"asset {name!r} has no layers", asset=name)
                row = next((l for l in layers if l["id"] == args.layer_id), None)
                if row is None:
                    raise NotFoundError(f"unknown layer id {args.layer_id!r}; layers: {[l['id'] for l in layers]}",
                                        layer_id=args.layer_id)
                if row["sha256"] != args.expected_layer_sha256:
                    raise ConflictError(f"assets/{name}/layers/{row['file']}", args.expected_layer_sha256,
                                        row["sha256"])
            previous = res["previous_sha256"] if entries else None
            if has_props:
                res = project.set_layer_props(name, args.layer_id, **props, **kw)
                entries.append(res["entry_id"])
            res = dict(res, entries=entries)
            if previous is not None:
                res["previous_sha256"] = previous
    elif action == "delete":
        res = project.delete_layer(name, args.layer_id, **kw)
    elif action == "reorder":
        order = _parse_csv(args.order)
        if not order:
            raise InputError("--order needs comma-separated layer ids, bottom -> top", param="order",
                             hint="see the ids with: mode8 layers list --asset " + str(name))
        res = project.reorder_layers(name, order, **kw)
    elif action == "merge_down":
        res = project.merge_layer_down(name, args.layer_id, **kw)
    elif action == "flatten":
        res = project.flatten_asset_layers(name, **kw)
    else:  # pragma: no cover - argparse enforces the choices
        raise InputError(f"unknown layers action {action!r}")
    return {"ok": True, "action": action, **res}


def _config_conflict(path: str, conflicts: dict) -> InputError:
    """`mode8 init` on an existing project with --name / --default-palette / --default-size / --comfy-url values
    that differ from its mode8.toml (an existing config is never rewritten; edit mode8.toml instead)."""
    flags = ", ".join(f"{flag} {c['given']!r} (mode8.toml {c['key']} = {c['config']!r})"
                      for flag, c in conflicts.items())
    return InputError(f"{path} already exists and differs from {flags}; init never rewrites an existing "
                      "config -- edit mode8.toml instead", path=path, conflicts=conflicts,
                      param=next(iter(conflicts)).lstrip("-").replace("-", "_"),
                      hint=f"edit {path}, or drop {', '.join(conflicts)}")


def _cmd_init(args: argparse.Namespace) -> dict:
    """`mode8 init [DIR]`, `mode8 init DIR --template T [--force]` and `mode8 init --list-templates`."""
    if args.refresh_godot or args.assets is not None:
        if not args.refresh_godot:
            raise InputError("--assets only applies with --refresh-godot", param="assets",
                             hint="e.g. mode8 init --refresh-godot --assets hero,slime")
        given = [flag for flag, value in (("--template", args.template), ("--list-templates", args.list_templates),
                                          ("--force", args.force), ("--name", args.name),
                                          ("--default-palette", args.default_palette),
                                          ("--default-size", args.default_size), ("--comfy-url", args.comfy_url))
                 if value]
        if given:
            raise InputError(f"--refresh-godot cannot be combined with {', '.join(given)} (it re-exports an existing "
                             "starter's art and changes nothing else)", param=given[0].lstrip("-").replace("-", "_"),
                             hint="drop " + ", ".join(given))
        root = args.directory if args.directory != "." else (_project_root_arg(None, required=False))
        assets = _parse_csv(args.assets)
        if args.assets is not None and not assets:
            raise InputError("--assets needs comma-separated asset names", param="assets")
        return _starters().refresh_godot(root, assets=assets)
    if args.list_templates:
        starters = _starters()
        res: dict = {"templates": list(starters.TEMPLATES)}
        describe = getattr(starters, "describe_templates", None)
        if describe is not None:
            res["details"] = describe()
        return res
    if args.template is None:
        if args.force:
            raise InputError("--force only applies with --template", param="force",
                             hint="e.g. mode8 init my-game --template platformer --force")
        root = pathlib.Path(args.directory)
        cfg_path = root / "mode8.toml"
        size = _parse_size(args.default_size)
        if cfg_path.is_file():
            current = Mode8Project(root).load_config()  # version-checked before anything else
            given = {"--name": ("name", args.name), "--default-palette": ("default_palette", args.default_palette),
                     "--default-size": ("default_size", list(size) if size else None),
                     "--comfy-url": ("comfy_url", args.comfy_url)}
            conflicts = {flag: {"key": key, "given": value, "config": current.get(key)}
                         for flag, (key, value) in given.items() if value is not None and value != current.get(key)}
            if conflicts:
                raise _config_conflict(str(cfg_path.resolve()), conflicts)
        created = not cfg_path.is_file()
        cfg = init_project(
            root,
            name=args.name,
            default_palette=args.default_palette or "nes_crimson_hero",
            default_size=size or DEFAULT_ASSET_SIZE,
            comfy_url=args.comfy_url or DEFAULT_COMFY_URL,
        )
        return {"project_root": str(root.resolve()), "created": created, "config": cfg}
    starters = _starters()
    if args.template not in starters.TEMPLATES:
        raise InputError(f"unknown template {args.template!r}; choose from {', '.join(starters.TEMPLATES)}",
                         param="template", suggestions=suggest(args.template, starters.TEMPLATES),
                         hint="all templates: mode8 list templates")
    fixed = [flag for flag, value in (("--default-palette", args.default_palette),
                                      ("--default-size", args.default_size),
                                      ("--comfy-url", args.comfy_url)) if value is not None]
    if fixed:
        raise InputError(f"{', '.join(fixed)} cannot be combined with --template (the template sets the project "
                         "palette and asset sizes; edit mode8.toml afterwards)",
                         param=fixed[0].lstrip("-").replace("-", "_"), hint="drop " + ", ".join(fixed))
    return starters.scaffold_project(args.directory, args.template, name=args.name, force=args.force)


def _emit(res: dict, **dumps_kw) -> None:
    """Print one success document: every CLI JSON result carries ``"ok": true`` first.

    Defaults taken from the current project (``--palette``, gen ``--size``, ``--project-root``) are reported
    as ``project_defaults``. With ``--human`` the same document is printed as a short summary."""
    doc = {"ok": True, **{k: v for k, v in res.items() if k != "ok"}}
    if _OUT.applied and "project_defaults" not in doc:
        doc["project_defaults"] = {"project_root": (_OUT.project or {}).get("root"), **_OUT.applied}
    if _OUT.quiet:  # printed by _main only when the command exits 1 (a failed check)
        _OUT.held = {"doc": doc, "dumps_kw": dumps_kw}
        return
    _print_doc(doc, **dumps_kw)


def _print_doc(doc: dict, **dumps_kw) -> None:
    if _OUT.human:
        print(_render(doc))
        return
    print(json.dumps(doc, **dumps_kw))


def _render(doc: dict) -> str:
    from .humanize import Ctx, render_report, style_for

    ctx = Ctx(style_for(sys.stdout), args=vars(_OUT.args) if _OUT.args is not None else {}, project=_OUT.project)
    return render_report(_OUT.cmd, json.loads(json.dumps(doc, default=str)), ctx)


def _progress(label: str, detail: str = ""):
    """A self-updating stderr status line for a long command (human format, not --quiet, stderr a terminal),
    else None."""
    if not _OUT.human or _OUT.quiet:
        return None
    from .humanize import Progress

    return Progress.maybe(label, detail=detail)


def _with_progress_kw(fn, progress, total: int, kind: str = "gen") -> dict:
    """``{"on_progress": cb}`` when `fn` accepts it and a progress line is shown."""
    if progress is None:
        return {}
    try:
        if "on_progress" not in inspect.signature(fn).parameters:
            return {}
    except (TypeError, ValueError):
        return {}
    from .humanize import gen_progress_callback

    return {"on_progress": gen_progress_callback(progress, total, kind=kind)}


def _project_asset_root(inputs: list[str]) -> str | None:
    """The project root when `inputs` is one asset name of the current project (``mode8 export hero``), not a
    path that exists; else None."""
    if len(inputs) != 1 or os.path.exists(inputs[0]) or not re.fullmatch(r"[A-Za-z0-9_-]+", inputs[0]):
        return None
    proj = _project()
    if not proj:
        return None
    _OUT.applied["project_root"] = proj["root"]
    return proj["root"]


def _comfy(args: argparse.Namespace) -> str:
    """The ComfyUI URL this run uses: --comfy-url > COMFY_URL > the project's mode8.toml > the default."""
    return resolve_comfy_url(args.comfy_url or None)


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "schema":
        from .schema import build_schema, dumps_schema

        doc = {"ok": True, **build_schema(args.section)}
        if _OUT.quiet:
            return OK
        if _OUT.human and args.section is None:
            print(_render(doc))  # an overview; the full document is for machines (piped / --json)
        elif _OUT.human:
            print(dumps_schema(doc, indent=2))
        else:
            print(dumps_schema(doc))
        return OK

    if args.cmd == "init":
        res = _cmd_init(args)
        _emit(res)
        return CHECK_FAILED if res.get("pass") is False else OK

    if args.cmd == "list":
        _emit(_cmd_list(args.what))
        return OK

    if args.cmd == "draft":
        res = _cmd_draft(args)
        _emit(res)
        return OK

    if args.cmd == "gen":
        from .mcp_server import draft_required_error

        err = draft_required_error(args.preset, args.art_type, args.draft, cli=True)
        if err is not None:
            raise err
        # No --palette and no --colors: an auto palette of the art type's size (BC4), or the project's palette.
        pal = _resolve_opt_palette(args.palette, project_default=args.colors is None)
        size = _parse_size(args.size)
        proj = _project()
        if size is None and not args.draft and args.art_type in (None, "sprite") and proj and proj["default_size"]:
            size = tuple(proj["default_size"])
            _OUT.applied["size"] = list(size)
        comfy_url = _comfy(args)
        progress = _progress("gen", f"connecting to ComfyUI at {comfy_url}")
        with _review_sheet_cols(generate_asset, args.sheet_cols) as sheet_kw, \
                (progress or contextlib.nullcontext()):
            sheet_kw = {**sheet_kw, **_with_progress_kw(generate_asset, progress, args.n)}
            res = generate_asset(
                prompt=args.prompt,
                out_path=args.out,
                palette_path=pal,
                preset=args.preset,
                draft_path=args.draft,
                ref_path=args.ref,
                size=size,
                bg=args.bg,
                n=args.n,
                seed=args.seed,
                res=args.res,  # None: matched to --size (BC2)
                outline_black=args.outline_black,  # None: outline only where the art has none (BC7)
                midnight_sky=args.midnight_sky,
                sheet_path=args.sheet,
                key_tol=args.key_tol,
                keep_candidates=args.keep_candidates,
                workflow_path=args.workflow,
                art_type=args.art_type,
                colors=args.colors,
                metric=args.metric,
                dither=args.dither,
                tile_x=args.tile_x,
                tile_y=args.tile_y,
                key_color=args.key_color,
                despill=args.despill,
                comfy_url=comfy_url,
                prompt_mode=args.prompt_mode,
                min_pose_match=args.min_pose_match,
                backend_wait_s=args.backend_wait,
                passes=args.passes,  # None: 2 for a draft-guided run, else 1 (T1-1)
                **sheet_kw,
            )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "inpaint":
        pal = _resolve_opt_palette(args.palette)
        comfy_url = _comfy(args)
        progress = _progress("inpaint", f"connecting to ComfyUI at {comfy_url}")
        with _review_sheet_cols(inpaint_region, args.sheet_cols) as sheet_kw, \
                (progress or contextlib.nullcontext()):
            sheet_kw = {**sheet_kw, **_with_progress_kw(inpaint_region, progress, args.n, kind="inpaint")}
            res = inpaint_region(
                args.master,
                args.mask,
                args.prompt,
                pal,
                out_path=args.out,
                pin_mask=args.pins,
                preset=args.preset,
                n=args.n,
                seed=args.seed,
                outline_black=args.outline_black,
                key_tol=args.key_tol,
                sheet_path=args.sheet,
                keep_candidates=args.keep_candidates,
                workflow_path=args.workflow,
                comfy_url=comfy_url,
                passes=args.passes,
                **sheet_kw,
            )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "icons":
        pal = _resolve_opt_palette(args.palette, project_default=args.colors is None)
        comfy_url = _comfy(args)
        progress = _progress("icons", f"connecting to ComfyUI at {comfy_url}")
        with progress or contextlib.nullcontext():
            res = generate_icon_set(args.items, args.out_dir, palette_path=pal, size=_parse_size(args.size), n=args.n,
                                    seed=args.seed, sheet_path=args.sheet, keep_candidates=args.keep_candidates,
                                    comfy_url=comfy_url, colors=args.colors,
                                    **_with_progress_kw(generate_icon_set, progress, args.n))
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "cast":
        comfy_url = args.comfy_url if args.dry_run else _comfy(args)
        progress = None if args.dry_run else _progress("cast", f"connecting to ComfyUI at {comfy_url}")
        with progress or contextlib.nullcontext():
            res = generate_cast(args.manifest, args.out_dir, style_ref=args.style_ref, dry_run=args.dry_run,
                                comfy_url=comfy_url, passes=args.passes,
                                **_with_progress_kw(generate_cast, progress, 1, kind="cast"))
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "parts":
        im = Image.open(args.image).convert("RGBA")
        if args.propose:
            pmap, legend = propose_parts_from_draft(im, facing=args.facing)
        else:
            pmap, legend = default_parts_map(im, rig=args.rig, facing=args.facing)
        res = save_parts_map(pmap, args.out, legend=legend)
        if args.overlay:
            ov = render_parts_overlay(pmap, legend=legend)
            os.makedirs(os.path.dirname(os.path.abspath(args.overlay)), exist_ok=True)
            ov.save(args.overlay)
            res["overlay"] = args.overlay
        _emit(res)
        return OK

    if args.cmd == "anim":
        from .mcp_server import animate_with_sheet, default_anim_prefix

        if not args.rig and not args.rig_file:
            raise InputError("specify either --rig <name> or --rig-file <path.json>", param="rig")
        if args.parts and args.archetype:
            raise InputError("--archetype places the built-in rig's limbs; --parts drives the parts rig instead",
                             param="archetype", hint="drop --archetype or --parts")
        if args.parts:
            master_im = Image.open(args.master).convert("RGBA")
            rig_spec = load_rig_file(args.rig_file) if args.rig_file else args.rig
            try:
                frames, meta = render_parts_rig(
                    master_im,
                    args.parts,
                    rig_spec,
                    facing=args.facing,
                    frames_filter=_parse_csv(args.frames),
                )
            except InputError as exc:  # report the flag that supplied the rig (--rig-file / --rig)
                if exc.extra.get("param") in ("rig", "rig_spec"):
                    exc.extra["param"] = "rig_file" if args.rig_file else "rig"
                raise
            if args.prefix is not None:
                validate_output_name(args.prefix, "--prefix")
            stem = args.prefix or default_anim_prefix(args.master)
            os.makedirs(args.out_dir, exist_ok=True)
            written: list[str] = []
            for fname, fim in frames.items():
                fp = os.path.join(args.out_dir, f"{stem}_{fname}.png")
                fim.save(fp)
                written.append(fp)
            # The same <stem>.anim.json timing sidecar animate_sprite writes, so export / import keep the fps.
            sidecar = write_timing_sidecar(args.out_dir, stem, dict(zip(frames, written)),
                                           dict(meta, rig=args.rig or meta.get("rig")))  # same rig name as stdout
            if args.sheet:
                save_anim_sheet(master_im, frames, stem, args.sheet, animations=meta.get("animations"),
                                max_cols=args.sheet_cols)
            res = {
                "master": args.master,
                "parts": args.parts,
                "rig": args.rig or meta.get("rig"),
                "frames": written,
                "frame_names": list(frames.keys()),
                "animations": meta.get("animations", {}),
                "size": [master_im.width, master_im.height],
                "timing_sidecar": sidecar,
                "sheet": args.sheet,
            }
        else:
            res = animate_with_sheet(
                args.master,
                args.rig,
                args.out_dir,
                prefix=args.prefix,
                facing=args.facing,
                sheet_path=args.sheet,
                rig_file=args.rig_file,
                frames_filter=_parse_csv(args.frames),
                sheet_cols=args.sheet_cols,
                archetype=args.archetype,
            )
        _emit(res)
        return OK

    if args.cmd == "tile":
        pal = _resolve_opt_palette(args.palette, project_default=True)
        if (args.variant or args.variants > 1) and args.kind not in VARIANT_KINDS:
            raise InputError(f"--variant/--variants apply to terrain and side-view kinds, not {args.kind!r}",
                             param="variant" if args.variant else "variants",
                             hint="variant kinds: " + ", ".join(VARIANT_KINDS))
        if args.kind == "hud_portrait" and not args.source:
            raise InputError("hud_portrait needs --source SPRITE (the sprite whose face it frames)", param="source",
                             hint="e.g. mode8 tile hud_portrait --source sprites/hero.png --out hud/hero.png")
        if args.shadow and args.kind not in SHADOW_KINDS:
            raise InputError(f"--shadow applies to props, not {args.kind!r}", param="shadow",
                             hint="shadow kinds: " + ", ".join(SHADOW_KINDS))
        res = generate_tile(args.kind, args.out, pal, _parse_size(args.size), args.source, variant=args.variant,
                            variants=args.variants, outline="black" if args.outline_black else "dark",
                            shadow=args.shadow)
        _emit(res)
        return OK

    if args.cmd == "autotile":
        from .mcp_server import autotile_source_error

        err = autotile_source_error(args.source, cli=True)
        if err is not None:
            raise err
        pal = _resolve_opt_palette(args.palette, project_default=True)
        res = export_autotile(
            args.source,
            args.out_dir,
            name=args.name,
            palette_path=pal,
            layout=args.layout,
            formats=_check_formats(args.formats, AUTOTILE_FORMATS, "autotile"),
            godot_res_prefix=args.godot_res_prefix,
            border_px=args.border_px,
            style=args.style,
            view=args.view,
            outline_color=args.outline_color,
            physics=args.physics,
            occluders=args.occluders,
            size=_parse_size(args.size),
            variant=args.variant,
            interior_variants=args.interior_variants,
        )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "aseprite":
        if args.ase_cmd == "export":
            pal_list = None
            if args.palette:
                pal_arr = load_palette(_resolve_opt_palette(args.palette))
                pal_list = [tuple(int(v) for v in row) for row in pal_arr]
            if args.project_root or args.asset or args.layered:
                res = _aseprite_export_asset(args, pal_list)
                _emit(res)
                return OK
            if not args.inputs:
                raise InputError("mode8 aseprite export needs frame PNG inputs, or --project-root DIR --asset NAME",
                                 param="inputs", hint="e.g. mode8 aseprite export frames/hero --out hero.aseprite")
            one = pathlib.Path(args.inputs[0])
            if len(args.inputs) == 1 and one.is_dir() and (one / "master.m8.json").is_file() \
                    and (one.parent.name == "assets"):
                # A project asset folder (assets/<name>/): its frames and timing, not draft.png + master.png.
                args.project_root, args.asset, args.inputs = str(one.parent.parent), one.name, []
                res = _aseprite_export_asset(args, pal_list)
                _emit(res)
                return OK
            frames = _load_frame_dict(args.inputs)
            from .export import timing_sidecar_animations

            paths = _frame_paths(args.inputs)
            anims, sidecar = timing_sidecar_animations(paths)  # the fps / ticks `mode8 anim` recorded
            res = write_aseprite(
                args.out,
                frames,
                fps=args.fps,
                animations=anims,
                palette=pal_list,
                color_depth=args.color_depth,
            )
            res = dict(res, timing_sidecar=sidecar)
            _emit(res)
            return OK
        res = export_aseprite_to_pngs(args.source, args.out_dir, prefix=args.prefix)
        _emit(res)
        return OK

    if args.cmd == "lint":
        pal = _resolve_opt_palette(args.palette, project_default=True)
        allow_outline = args.allow_outline_black
        target_path = args.sprite
        fix_report = None
        if args.fix:
            im = Image.open(args.sprite).convert("RGBA")
            fixed, fix_report = fix_sprite_image(
                im,
                palette=pal,
                allow_outline_black=allow_outline,
                metric=args.metric,
                fix_interior_black=args.check_interior_black,
            )
            target_path = args.out or args.sprite
            os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
            fixed.save(target_path)
        if args.min_pose_match is not None and not args.draft:
            raise InputError("--min-pose-match needs --draft (the pose to match)", param="min_pose_match",
                             hint="e.g. --draft drafts/hero.png --min-pose-match 0.6")
        if args.dither_ok and not args.art_type:
            raise InputError("--dither-ok only applies with --art-type", param="dither_ok",
                             hint="e.g. --art-type sprite --dither-ok")
        res = lint_sprite(
            target_path,
            size=_parse_size(args.size),
            palette=pal,
            draft=args.draft,
            max_colors=args.max_colors,
            allow_outline_black=allow_outline,
            check_interior_black=args.check_interior_black,
            art_type=args.art_type,
            min_pose_match=args.min_pose_match,
            dither_ok=args.dither_ok,
        )
        if fix_report is not None:
            res["fixed"] = fix_report
        quality_res = None
        if _quality_requested(args):
            from .quality import check_quality

            with Image.open(target_path) as qim:
                qim.load()
                quality_res = check_quality(qim, palette=pal, rules=_quality_rules(args))
            res["quality"] = quality_res
        _emit(res)
        if not res["pass"]:
            return CHECK_FAILED
        return CHECK_FAILED if args.quality_strict and quality_res is not None and not quality_res["pass"] else OK

    if args.cmd == "pixelize":
        from .mcp_server import pixelize_file

        pal_path = _resolve_opt_palette(args.palette, project_default=args.colors is None)
        res = pixelize_file(args.source, args.out, size=_parse_size(args.size), palette=pal_path,
                            colors=args.colors, bg=args.bg, metric=args.metric, dither=args.dither,
                            despill=args.despill, preview=args.preview)
        _emit(res)
        return OK

    if args.cmd == "export":
        formats = _check_formats(args.formats, EXPORT_FORMATS, "export")
        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        engine_options: dict = {}
        if args.pixels_per_unit is not None:
            engine_options["pixels_per_unit"] = validate_pixels_per_unit(args.pixels_per_unit)
        if args.guid_namespace is not None:
            engine_options["guid_namespace"] = args.guid_namespace
        asset_root = _project_asset_root(args.inputs)
        if asset_root is not None:  # `mode8 export hero` inside a project (T5-5)
            from .export import export_project_asset

            res = export_project_asset(
                asset_root, args.inputs[0],
                out_dir=args.out_dir, name=args.name, formats=formats,
                animations=load_animations_file(args.animations) if args.animations else None,
                box_overrides=args.box_overrides, master=args.master, parts=args.parts,
                palette=_resolve_opt_palette(args.palette, project_default=True),
                engine_options=engine_options or None,
                fps=args.fps, gif_scale=args.gif_scale, godot_res_prefix=args.godot_res_prefix, padding=args.padding,
                facing=args.facing, bevel=args.bevel, strength=args.strength, levels=args.levels,
                **_emissive_kwargs(args), gif_transparent=args.gif_transparent, scene_kind=args.scene_kind,
                actor_script=args.actor_script, relief=args.relief, extrude=args.extrude,
                power_of_two=args.power_of_two,
            )
            _emit(res)
            return OK
        if not args.out_dir:
            raise InputError("mode8 export needs --out-dir DIR (only a project asset, `mode8 export ASSET` inside a "
                             "project, has a default)", param="out_dir",
                             hint="e.g. mode8 export frames/hero --out-dir exports/hero --name hero")
        res = export_sprites(
            src,
            args.out_dir,
            name=args.name or "sprite",
            formats=formats or list(DEFAULT_EXPORT_FORMATS),
            palette=_resolve_opt_palette(args.palette, project_default=True),
            engine_options=engine_options or None,
            animations=load_animations_file(args.animations) if args.animations else None,
            fps=args.fps,
            gif_scale=args.gif_scale,
            godot_res_prefix=args.godot_res_prefix,
            padding=args.padding,
            parts=args.parts,
            master=args.master,
            facing=args.facing,
            bevel=args.bevel,
            strength=args.strength,
            levels=args.levels,
            **_emissive_kwargs(args),
            gif_transparent=args.gif_transparent,
            scene_kind=args.scene_kind,
            actor_script=args.actor_script,
            relief=args.relief,
            extrude=args.extrude,
            power_of_two=args.power_of_two,
            box_overrides=args.box_overrides,
        )
        _emit(res)
        return OK

    if args.cmd == "ui":
        size = _parse_size(args.size)
        if args.preview_scale != 3 and not args.preview:
            raise InputError("--preview-scale only applies with --preview PNG", param="preview_scale",
                             hint="e.g. --preview shots/ui_mock.png --preview-scale 4")
        if args.source is not None:
            fixed = [flag for flag, value in (("--size", args.size), ("--style", args.style),
                                              ("--preview", args.preview)) if value is not None]
            if args.studs:
                fixed.append("--studs")
            if args.outline_black:
                fixed.append("--outline-black")
            if fixed:
                raise InputError(f"{', '.join(fixed)} cannot be combined with --source (a re-export keeps the "
                                 "hand-edited PNG's size and look)", param=fixed[0].lstrip("-"),
                                 hint="drop " + ", ".join(fixed))
            if args.margins is None:
                raise InputError("--source needs --margins L,T,R,B (the 9-slice borders of the hand-edited piece)",
                                 param="margins", hint="e.g. mode8 ui --source edits/panel.png --kinds panel "
                                 "--margins 4,4,4,4 --out-dir exports/ui")
        size = check_size(size)
        ui_kinds = _resolve_kinds(args, cmd="ui", default="all")
        res = generate_ui(
            ui_kinds,
            args.out_dir,
            # lint needs a file path, not a name; a --source re-export keeps its own colors (no project default)
            palette=_resolve_opt_palette(args.palette, project_default=args.source is None),
            style=args.style or "bevel",
            name=args.name,
            formats=_check_formats(args.formats, UI_FORMATS, "UI") or list(UI_FORMATS),
            godot_res_prefix=args.godot_res_prefix,
            source=args.source,
            margins=args.margins,
            sheet=args.sheet,
            size=size,
            font=_ui_font_arg(args.font),
            materials=_parse_materials(args.materials),
            studs=args.studs,
            outline_black=args.outline_black,
            preview=args.preview,
            preview_scale=args.preview_scale,
        )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "font":
        res = export_font(
            args.out_dir,
            name=args.name,
            color=args.color,
            outline=args.outline,
            shadow=args.shadow,
            scale=args.scale,
            formats=_check_formats(args.formats, FONT_EXPORT_FORMATS, "font") or list(FONT_EXPORT_FORMATS),
            mono=args.mono,
            charset=args.charset,
            kern=args.kern,
        )
        _emit(res)
        return OK

    if args.cmd == "import":
        from .importer import import_to_project

        res = import_to_project(
            args.source,
            _project_root_arg(args.project_root, required=False),
            args.name,
            cell_size=args.cell_size,
            cols=args.cols,
            rows=args.rows,
            margin=args.margin,
            spacing=args.spacing,
            keep_empty=args.keep_empty,
            frame_names=_parse_csv(args.frame_names),
            palette=args.palette,
            master_frame=args.master_frame,
            fps=args.fps,
            art_type=args.art_type,
            actor="cli",
            layers=args.layers,
        )
        _emit(res)
        return OK

    if args.cmd == "maps":
        from .maps import generate_lighting_maps

        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        res = generate_lighting_maps(
            src,
            args.out_dir,
            parts=args.parts,
            bevel=args.bevel,
            strength=args.strength,
            levels=args.levels,
            name=args.name,
            **_emissive_kwargs(args),
            relief=args.relief,
        )
        _emit(res, default=str)
        return OK

    if args.cmd == "recolor":
        return _cmd_recolor(args)

    if args.cmd == "fx":
        fx_kinds = _resolve_kinds(args, cmd="fx", default=None,
                                  example="e.g. mode8 fx explosion,sparkle --out-dir fx")
        res = generate_fx(
            fx_kinds,
            args.out_dir,
            source=args.source,
            palette=_resolve_opt_palette(args.palette, project_default=True),
            frame_count=args.frame_count,  # None: each effect's keyed count (8 standalone, 6 sprite)
            size=_parse_size(args.size),
            seed=args.seed,
            prefix=args.prefix,
            sheet=args.sheet,
            sheet_cols=args.sheet_cols,
            outline=args.outline,
        )
        _emit(res)
        return OK

    if args.cmd == "compose":
        if args.compose_cmd == "vn":
            res = compose_vn(
                args.backdrop,
                args.out,
                bust_path=args.bust,
                bust_align=args.bust_align,
                bust_offset=args.bust_offset,
                box_path=args.box,
                box_height=args.box_height,
                box_margin=args.box_margin,
                ui_style=args.ui_style,
                speaker=args.speaker,
                text=args.text,
                palette_path=_resolve_opt_palette(args.palette, project_default=False),
                clip_bust=args.clip_bust,
                preview_scale=args.preview,
            )
        else:
            res = compose_iso(
                args.spec,
                args.out,
                palette_path=_resolve_opt_palette(args.palette, project_default=False),
                preview_scale=args.preview,
            )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "doctor":
        res = run_doctor(comfy_url=args.comfy_url, preset=args.preset)
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "setup":
        progress = None if args.dry_run else _progress("setup")
        kw = {}
        if progress is not None and "on_progress" in inspect.signature(setup_models).parameters:
            from .humanize import download_progress_callback

            kw["on_progress"] = download_progress_callback(progress)
        with progress or contextlib.nullcontext():
            res = setup_models(args.comfy_dir, preset=args.preset, dry_run=args.dry_run, **kw)
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "skill":
        from .skill import install_skill, mcp_config_snippets, skill_info, skill_text

        chosen = sum(bool(x) for x in (args.install, args.mcp_config, args.print_skill))
        if chosen > 1:
            raise InputError("choose at most one of --install, --mcp-config, or --print", param="install")
        if args.global_install and not args.install:
            raise InputError("--global requires --install TARGET", param="global_install")
        if args.install:
            res = install_skill(args.install, args.dir, global_install=args.global_install)
            _emit(res)
            return OK
        if args.mcp_config:
            res = mcp_config_snippets(args.mcp_config)
            _emit(res)
            return OK
        if args.print_skill:
            _emit({"skill_path": skill_info()["skill_path"], "content": skill_text()})
            return OK
        _emit(skill_info())
        return OK

    if args.cmd == "verify":
        has_probe = bool(args.godot_project and args.probe_scene)
        has_render = bool(args.godot_project and args.render_scene)
        if not args.assets_dir and not (has_probe or has_render):
            raise InputError("specify --assets-dir DIR and/or --godot-project DIR with --probe-scene or --render-scene",
                             param="assets_dir", hint="e.g. mode8 verify --assets-dir frames --check-anim")
        if args.render_scene and not args.godot_project:
            raise InputError("--render-scene needs --godot-project DIR (the project the scene is in)",
                             param="render_scene", hint="e.g. --godot-project game --render-scene res://main.tscn")
        if args.render_golden and not args.render_scene:
            raise InputError("--render-golden needs --render-scene", param="render_golden",
                             hint="e.g. --render-scene res://main.tscn --render-golden shots/main.png")
        pal = _resolve_opt_palette(args.palette, project_default=True)
        res = run_verify(
            assets_dir=args.assets_dir,
            palette=pal,
            godot_project=args.godot_project,
            probe_scene=args.probe_scene,
            max_dx=args.max_dx,
            godot_bin=args.godot_bin,
            check_interior_black=args.check_interior_black,
            exclude=_parse_csv(args.exclude),
            check_anim=bool(args.check_anim),
            max_foot_drift=args.max_foot_drift,  # None: scaled with the frame height
            max_bbox_jitter=args.max_bbox_jitter,
            include_root=bool(args.include_root),
            render_scene=args.render_scene,
            render_golden=args.render_golden,
            render_frame=args.render_frame,
            render_max_diff_pixels=args.render_max_diff,
            **({"quality": True, "quality_rules": _quality_rules(args), "quality_strict": bool(args.quality_strict)}
               if _quality_requested(args) else {}),
        )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "layers":
        res = _cmd_layers(args)
        _emit(res)
        return OK

    if args.cmd == "mcp":
        return run_stdio_server()

    if args.cmd == "studio":
        from .studio import run_studio

        kw = {}
        if _OUT.human and "ready" in inspect.signature(run_studio).parameters:
            kw["ready"] = lambda doc: print(_render(doc))  # a terminal: the URL in words, not the JSON line
        return run_studio(
            project_root=args.directory,
            host=args.host,
            port=args.port,
            open_browser=not args.no_browser,
            comfy_url=args.comfy_url,
            allow_hosts=_parse_csv(args.allow_host),
            **kw,
        )

    return USAGE


def _subparser(ap: argparse.ArgumentParser, cmd: str) -> argparse.ArgumentParser:
    """The subparser of `cmd` (falls back to `ap`); `cmd` may be a path such as ``"layers add"``."""
    parser = ap
    for part in cmd.split():
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction) and part in action.choices:
                parser = action.choices[part]
                break
        else:
            return parser
    return parser


# Every user-supplied *input* path argument, per command path: dest -> "file" | "dir" | "path" (either).
# A missing one is a NotFoundError (an InputError: exit 2, ``error.path``) before the command runs.
# (Output paths -- --out, --out-dir, --sheet ... -- are created; `export` / `autotile` inputs also accept
# globs, prefixes or tile kinds and are checked by the library itself, with the same NotFoundError.)
INPUT_PATHS: dict[str, dict[str, str]] = {
    "draft": {"source": "file"},
    "gen": {"draft": "file", "ref": "file", "workflow": "file"},
    "inpaint": {"master": "file", "mask": "file", "pins": "file", "workflow": "file"},
    "cast": {"manifest": "file", "style_ref": "file"},
    "parts": {"image": "file"},
    "anim": {"master": "file", "rig_file": "file", "parts": "file"},
    "tile": {"source": "file"},
    "aseprite export": {"inputs": "path"},
    "aseprite import": {"source": "file"},
    "lint": {"sprite": "file", "draft": "file"},
    "pixelize": {"source": "file"},
    "export": {"parts": "file", "master": "file", "animations": "file", "box_overrides": "file"},
    "ui": {"source": "file"},
    "import": {"source": "path"},
    "maps": {"inputs": "path", "parts": "file"},
    "recolor": {"inputs": "path", "color_map": "file"},
    "fx": {"source": "file"},
    "compose vn": {"backdrop": "file", "bust": "file", "box": "file"},
    "compose iso": {"spec": "file"},
    "verify": {"assets_dir": "dir", "godot_project": "dir", "render_golden": "file"},
    "layers add": {"image_path": "file"},
    "layers set": {"image_path": "file"},
}
_REQUIRE = {"file": require_file, "dir": require_dir, "path": require_path}

# Every output *file* argument whose format is fixed, per command path: dest -> accepted suffixes. An output
# that is an existing directory or has another suffix is an InputError (exit 2) before the command runs.
_PNG = (".png",)
OUTPUT_FILES: dict[str, dict[str, tuple[str, ...]]] = {
    "draft": {"out": _PNG},
    "gen": {"out": _PNG, "sheet": _PNG},
    "inpaint": {"out": _PNG, "sheet": _PNG},
    "icons": {"sheet": _PNG},
    "parts": {"out": _PNG, "overlay": _PNG},
    "anim": {"sheet": _PNG},
    "tile": {"out": _PNG},
    "aseprite export": {"out": (".aseprite", ".ase")},
    "lint": {"out": _PNG},
    "pixelize": {"out": _PNG},
    "ui": {"sheet": _PNG, "preview": _PNG},
    "fx": {"sheet": _PNG},
    "compose vn": {"out": _PNG},
    "compose iso": {"out": _PNG},
}


def _command_path(args: argparse.Namespace) -> str:
    sub = getattr(args, "ase_cmd", None) or getattr(args, "layers_cmd", None) or getattr(args, "compose_cmd", None)
    return f"{args.cmd} {sub}" if sub else args.cmd


# Output *directory* arguments, per command path: an existing non-directory there is an InputError (exit 2).
OUTPUT_DIRS = ("out_dir", "keep_candidates")
# Every dest that names something the command writes (for wrapping an OSError while writing it).
OUTPUT_DESTS = ("out", "out_dir", "sheet", "overlay", "keep_candidates")


def _check_input_paths(ap: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Refuse a missing user-supplied input path (see :data:`INPUT_PATHS`) with a NotFoundError, and an output
    path that cannot be one (a directory for a file, a file for a directory) with an InputError."""
    cmd = _command_path(args)
    wanted = INPUT_PATHS.get(cmd, {})
    outputs = OUTPUT_FILES.get(cmd, {})
    labels = {a.dest: (a.option_strings[-1] if a.option_strings else a.dest) for a in _subparser(ap, cmd)._actions}
    for dest, kind in wanted.items():
        value = getattr(args, dest, None)
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                _REQUIRE[kind](item, labels.get(dest, dest))
    for dest, exts in outputs.items():
        value = getattr(args, dest, None)
        if value is not None:
            require_output_file(value, labels.get(dest, dest), exts)
    for dest in OUTPUT_DIRS:
        value = getattr(args, dest, None)
        if isinstance(value, str) and value and os.path.exists(value) and not os.path.isdir(value):
            raise InputError(f"{labels.get(dest, dest)} {value} is a file, expected a directory", param=dest,
                             path=value, hint="choose another directory name")


def _stdout_closed() -> int:
    """stdout's reader went away (``mode8 ... | head``): point fd 1 at devnull so the interpreter's
    final flush cannot fail again, and exit with ``RUNTIME`` (documented in :mod:`mode8.exitcodes`)."""
    with contextlib.suppress(OSError, ValueError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    return RUNTIME


def main(argv: list[str] | None = None) -> int:
    try:
        try:
            code = _main(argv)
        except SystemExit:
            sys.stdout.flush()  # argparse usage / --help / --version output: surface a broken pipe here
            raise
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        return _stdout_closed()
    except KeyboardInterrupt:
        # Ctrl-C: no traceback; the conventional 128 + SIGINT exit status (what an uncaught interrupt gives).
        if _OUT.human:
            print("\ninterrupted", file=sys.stderr)
        else:
            print(json.dumps({"ok": False, "error": {"type": "KeyboardInterrupt", "msg": "interrupted"}}))
        return 130


# Flags of Mode 8 1.0 that are gone: (command or "*", flag) -> (suggestions, hint) for the usage error.
RETIRED_FLAGS: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {
    ("*", "--format"): (("--json", "--human"), "--format was replaced by --json / --human (the report format); "
                        "export file formats are --formats"),
    ("lint", "--min-iou"): (("--min-pose-match",), "--min-iou was renamed --min-pose-match (without it the pose "
                            "match is advisory)"),
    ("gen", "--strength"): ((), "--strength was removed with the zctrl preset (no preset uses it); drop it"),
}


# Choice values that are gone: (command path, dest, value) -> (suggestions, hint) for the usage error.
RETIRED_CHOICES: dict[tuple[str, str, str], tuple[tuple[str, ...], str]] = {
    ("gen", "bg", "corners"): (("transparent",), "--bg corners is now --bg transparent (key the backdrop to alpha)"),
    ("gen", "bg", "opaque"): (("keep",), "--bg opaque is now --bg keep (the backdrop as drawn)"),
    ("gen", "bg", "none"): ((), "--bg none was removed: omit --bg for the art type's default"),
    ("pixelize", "bg", "corners"): (("transparent",), "--bg corners is now --bg transparent"),
    **{("gen", "art_type", kind): ((), pointer.replace("`", "")) for kind, pointer in REMOVED_ART_TYPES.items()},
}


def _take_format_flags(argv: list[str]) -> tuple[list[str], list[str], bool]:
    """(`argv` without ``--json`` / ``--human`` / ``-q`` / ``--quiet``, the format switches found, whether
    ``--quiet`` was given), anywhere before a ``--``."""
    rest: list[str] = []
    found: list[str] = []
    quiet = False
    for i, tok in enumerate(argv):
        if tok == "--":
            rest += argv[i:]
            break
        if tok in FORMAT_FLAGS:
            found.append(tok)
        elif tok in QUIET_FLAGS:
            quiet = True
        else:
            rest.append(tok)
    return rest, found, quiet


def _main(argv: list[str] | None) -> int:
    from .humanize import resolve_format

    argv, switches, quiet = _take_format_flags(list(sys.argv[1:] if argv is None else argv))
    _OUT.reset(resolve_format(FORMAT_FLAGS[switches[-1]] if switches else None), quiet=quiet)
    if argv[:1] == ["help"]:  # `mode8 help [command]` = `mode8 [command] --help`
        argv = [*argv[1:], "--help"]
    ap = _build_parser()
    if len(set(switches)) > 1:
        _OUT.hint = "pick one: --json (machine envelope) or --human (summary)"
        ap.error("argument --human: not allowed with argument --json")
    if not argv and _OUT.human:  # bare `mode8` on a terminal: the grouped help, not an error
        print(ap.format_help(), end="")
        return OK
    args, extras = ap.parse_known_args(argv)
    _OUT.args = args
    _OUT.cmd = _command_path(args)
    if extras:
        # Report the subcommand's usage (e.g. `mode8 lint`), not the top-level one (argparse's parse_args
        # would raise this from the top-level parser).
        sp = _subparser(ap, _command_path(args))
        flag = next((e.split("=", 1)[0] for e in extras if e.startswith("--")), None)
        if flag:
            _OUT.suggestions = suggest(flag, [o for a in sp._actions for o in a.option_strings if o.startswith("--")])
        retired = RETIRED_FLAGS.get((_OUT.cmd, flag)) or RETIRED_FLAGS.get(("*", flag))
        if retired:
            _OUT.suggestions, _OUT.hint = list(retired[0]), retired[1]
        sp.error(f"unrecognized arguments: {' '.join(extras)}")
    for dest, flag in (("size", "--size"), ("default_size", "--default-size")):
        if getattr(args, dest, None):
            try:
                _parse_size(getattr(args, dest))
            except argparse.ArgumentTypeError as exc:
                # Report the subcommand's usage (e.g. `mode8 init`), not the top-level one.
                _subparser(ap, _command_path(args)).error(f"argument {flag}: {exc}")
    try:
        _check_input_paths(ap, args)
        code = _dispatch(args)
        if _OUT.held is not None and code != OK:  # --quiet: a failed check still shows its report
            _print_doc(_OUT.held["doc"], **_OUT.held["dumps_kw"])
        return code
    except (BrokenPipeError, KeyboardInterrupt):
        raise
    except Exception as exc:
        # InputError (an invalid user-supplied value) -> 2, like an argparse usage error; anything else -> 3.
        exc = _wrap_output_error(as_input_error(exc), ap, args)
        payload = error_payload(exc)
        _explain(payload["error"], exc, ap, args)
        if _OUT.human:
            _print_human_error(payload["error"])
        else:
            print(json.dumps(payload))
        return USAGE if isinstance(exc, InputError) else RUNTIME


def _flag_labels(ap: argparse.ArgumentParser, args: argparse.Namespace) -> dict[str, str]:
    return {a.dest: (a.option_strings[-1] if a.option_strings else a.dest)
            for a in _subparser(ap, _command_path(args))._actions if a.dest not in ("help",)}


def _wrap_output_error(exc: BaseException, ap: argparse.ArgumentParser, args: argparse.Namespace) -> BaseException:
    """An OSError while writing an output the user named (--out, --out-dir, --sheet ...) is that argument's
    problem: an InputError (exit 2) that names the flag, instead of a raw RUNTIME traceback message."""
    if not isinstance(exc, OSError) or isinstance(exc, InputError) or not getattr(exc, "filename", None):
        return exc
    failed = os.path.abspath(str(exc.filename))
    labels = _flag_labels(ap, args)
    for dest in OUTPUT_DESTS:
        value = getattr(args, dest, None)
        if not isinstance(value, str) or not value:
            continue
        target = os.path.abspath(value)
        if failed == target or failed.startswith(target + os.sep) or target.startswith(failed + os.sep):
            reason = (exc.strerror or type(exc).__name__).lower()
            what = "a file is in the way" if isinstance(exc, (NotADirectoryError, FileExistsError)) else reason
            return InputError(f"cannot write {labels.get(dest, dest)} {value}: {what} ({exc.filename})", param=dest,
                              path=value, hint="choose a location you can write to")
    return exc


# A snake_case word that is not part of a path or file name (``out_dir`` yes, ``/tmp/out_dir/a.png`` no).
_SNAKE_RE = re.compile(r"(?<![-\w/\\.])([a-z]+(?:_[a-z0-9]+)+)(?![\w/\\-]|\.\w)")


def _explain(err: dict, exc: BaseException, ap: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Make an error object CLI-shaped: flag wording in ``msg`` (``frame_count`` -> ``--frame-count``), and a
    ``hint`` (the next step) on every error, plus ``suggestions`` for a mistyped path."""
    labels = _flag_labels(ap, args)
    flags = {d: f for d, f in labels.items() if f.startswith("--")}
    msg = err.get("msg", "")
    if isinstance(msg, str) and flags:
        # A message written for the Python API names a parameter (frame_count); say the flag (--frame-count),
        # unless the message already does.
        err["msg"] = _SNAKE_RE.sub(lambda m: m.group(1) if flags.get(m.group(1), "\0") in msg
                                   else flags.get(m.group(1), m.group(1)), msg)
    if err.get("type") == "NotFoundError" and isinstance(err.get("path"), str) and "suggestions" not in err:
        near = _nearby_paths(err["path"])
        if near:
            err["suggestions"] = near
    if err.get("hint"):
        return
    cmd = _OUT.cmd or "COMMAND"
    hint = None
    etype = err.get("type")
    text = f"{etype} {msg}".lower()
    if isinstance(exc, InputError):
        if etype == "NotFoundError" and "project" in text:
            hint = "create one with mode8 init DIR, or pass --project-root"
        elif etype == "NotFoundError" and err.get("path"):
            base, missing = _split_missing(str(err["path"]))
            if not missing:
                hint = f"{err['path']} exists, but it is not a regular file or folder"
            else:
                where = f"{base}{os.sep}" if base else "the current folder"
                hint = f"{where} has no {missing[0] + (os.sep if len(missing) > 1 else '')}"
        elif etype in ("NothingToUndoError", "NothingToRedoError"):
            hint = "see the asset's history in Studio"
        elif etype == "AssetExistsError":
            hint = "pick another --name, or edit the existing asset"
        else:
            ex = COMMAND_EXAMPLES.get(cmd)
            hint = f"example: {ex[0]}" if ex else f"see: mode8 {cmd} --help"
    elif etype == "ConflictError":
        hint = "the file changed since you read it; read it again and retry with the new SHA-256"
    elif etype == "ProjectVersionError":
        hint = "this project was saved by a newer Mode 8: update Mode 8 (as you installed it), then retry"
    elif etype == "LayeredAssetError":
        hint = "edit it layer by layer (mode8 layers ...), or flatten it first: mode8 layers flatten"
    elif any(k in text for k in ("comfy", "connection refused", "urlopen", "timed out", "backend")):
        hint = "is ComfyUI running? check the setup with: mode8 doctor"
    elif isinstance(exc, PermissionError):
        hint = "check the file permissions"
    else:
        hint = "unexpected; please report it with the command line at https://github.com/danexpo/mode8/issues"
    err["hint"] = hint


def _split_missing(path: str) -> tuple[str, list[str]]:
    """(the longest existing ancestor of `path`, the path components below it)."""
    parts: list[str] = []
    head = os.path.normpath(path)
    while head and not os.path.exists(head):
        head, tail = os.path.split(head)
        if not tail:
            break
        parts.insert(0, tail)
    return head, parts


def _nearby_paths(path: str) -> list[str]:
    """Existing paths that `path` was probably meant to be (each missing component replaced by its closest
    sibling name), for "did you mean"."""
    base, missing = _split_missing(path)
    if not missing:
        return []
    out: list[str] = []
    cur = base
    for i, part in enumerate(missing):
        try:
            names = os.listdir(cur or ".")
        except OSError:
            return []
        if i < len(missing) - 1:
            names = [n for n in names if os.path.isdir(os.path.join(cur or ".", n))]
            best = suggest(part, names, limit=1)
            if not best:
                return []
            cur = os.path.join(cur, best[0])
        else:
            out = [os.path.join(cur, n) for n in suggest(part, names, limit=3)]
    return out


# ------------------------------------------------------------------------------------------- mode8 list

def _cmd_list(what: str | None) -> dict:
    """`mode8 list [WHAT]`: the shapes of the MCP resources (palettes) or ``{what, label, items}``."""
    from .mcp_server import list_archetypes, list_palettes

    if what is None:
        counts = {t: len(_cmd_list(t).get("items") or _cmd_list(t).get("palettes") or []) for t in LIST_TOPICS}
        return {"what": None, "label": "list", "topics": counts,
                "items": [{"name": t, "about": f"{n} names: mode8 list {t}"} for t, n in counts.items()],
                "example": "mode8 list palettes"}
    if what == "palettes":
        pals = [dict(p, source="bundled") for p in list_palettes()]
        proj = _project()
        if proj:
            from .pixelize import load_palette as _load
            from .project import project_palette_names

            names = {p["name"] for p in pals}
            for stem in project_palette_names(proj["root"]):
                path = os.path.join(proj["root"], "palettes", f"{stem}.gpl")
                try:
                    cols = _load(path)
                except Exception:  # noqa: BLE001 - an unreadable project palette is skipped, as bundled ones
                    continue
                row = {"name": stem, "path": path, "count": int(len(cols)), "source": "project",
                       "colors": ["#{:02x}{:02x}{:02x}".format(*(int(v) for v in c)) for c in cols]}
                pals = [p for p in pals if p["name"] != stem] if stem in names else pals
                pals.append(row)
        return {"what": "palettes", "palettes": sorted(pals, key=lambda p: (p["source"] != "project", p["name"]))}
    if what == "archetypes":
        from .gen import ART_TYPES  # noqa: F401  (archetype metadata lives with the drafts)

        from .drafts import ARCHETYPE_INFO

        poses = {a: list((ARCHETYPE_INFO.get(a) or {}).get("poses") or ["idle"]) for a in ARCHETYPES}
        return {"what": what, "label": "archetype", "archetypes": list(ARCHETYPES), "poses": poses,
                "items": [{"name": a, "about": _archetype_about(a), "poses": poses[a]} for a in ARCHETYPES],
                "example": "mode8 draft knight_right --pose walk_0 --out drafts/hero_walk_0.png"}
    if what == "tiles":
        info = list_archetypes()
        animated = set(info.get("animated_tile_kinds") or [])
        return {"what": what, "label": "tile kind", "tile_kinds": info["tile_kinds"],
                "animated_tile_kinds": sorted(animated),
                "items": [{"name": k, "about": "animated" if k in animated else ""} for k in info["tile_kinds"]],
                "example": "mode8 tile brick --out tiles/brick.png"}
    if what == "rigs":
        rigs = list_archetypes()["rigs"]
        return {"what": what, "label": "rig", "rigs": rigs,
                "items": [{"name": r, "about": ", ".join(m.get("animations") or {}) +
                           (f" (faces {m['canonical_facing']})" if m.get("canonical_facing") else "")}
                          for r, m in rigs.items()],
                "example": "mode8 anim sprites/hero.png --rig humanoid --out-dir frames/hero"}
    if what == "templates":
        starters = _starters()
        details = starters.describe_templates()
        return {"what": what, "label": "starter template", "templates": list(starters.TEMPLATES), "details": details,
                "items": [{"name": d["template"], "about": f"{str(d['description']).split(': ')[0].rstrip('.')} "
                           f"{chr(183)} {len(d.get('assets') or [])} assets {chr(183)} {d['palette']}"}
                          for d in details],
                "example": "mode8 init my-game --template platformer"}
    if what == "art-types":
        from .gen import art_type_catalog

        cat = art_type_catalog()
        return {"what": what, "label": "art type", "art_types": cat,
                "items": [{"name": c["id"], "about": f"{c['label']}: {_size_text(c['default_size'])}, preset "
                           f"{c['preset']}" + (", transparent" if c.get("transparent") else "")} for c in cat],
                "example": 'mode8 gen "red potion" --art-type icon --colors 12 --out potion.png'}
    if what == "formats":
        from .contract import format_catalog

        cat = format_catalog()
        items = []
        for command, info in cat.items():
            for fmt, row in info["formats"].items():
                items.append({"name": fmt, "command": command, "about": row["about"], "files": row["files"],
                              "stability": row["stability"], "default": row["default"]})
        return {"what": what, "label": "format", "formats": cat, "items": items,
                "example": "mode8 export frames/hero --out-dir exports/hero --formats godot,godot_scene,gif"}
    if what == "materials":
        from .ramps import MATERIALS

        return {"what": what, "label": "material", "materials": {k: list(v.get("aliases") or [])
                                                                 for k, v in MATERIALS.items()},
                "items": [{"name": k, "about": ("also " + ", ".join(v["aliases"])) if v.get("aliases") else ""}
                          for k, v in MATERIALS.items()],
                "example": "mode8 ui --out-dir exports/ui --materials body=stone,accent=gold"}
    from .fx import FX_KINDS as kinds

    sprite_kinds = set(getattr(__import__("mode8.fx", fromlist=["SPRITE_FX_KINDS"]), "SPRITE_FX_KINDS", ()) or ())
    return {"what": "fx", "label": "effect", "fx_kinds": list(kinds),
            "items": [{"name": k, "about": "needs --source SPRITE" if k in sprite_kinds else "standalone"}
                      for k in kinds],
            "example": "mode8 fx --kinds explosion --size 32x32 --out-dir fx"}


def _size_text(size) -> str:
    return f"{size[0]}x{size[1]}" if isinstance(size, (list, tuple)) and len(size) == 2 else ""


def _archetype_about(name: str) -> str:
    try:
        from .drafts import ARCHETYPE_INFO  # type: ignore[attr-defined]

        info = ARCHETYPE_INFO[name]
        bits = [f"{info['size'][0]}x{info['size'][1]}".ljust(9) + str(info.get("subject") or name)]
        poses = info.get("poses") or []
        bits += [f"{info['view']}" if info.get("view") else "", f"faces {info['facing']}" if info.get("facing") else "",
                 f"rig {info['rig']}" if info.get("rig") else "", f"{len(poses)} poses" if len(poses) > 1 else ""]
        return " · ".join(b for b in bits if b)
    except (ImportError, KeyError, TypeError, IndexError):
        pass
    facing = " facing right" if name.endswith("_right") else " facing left" if name.endswith("_left") else ""
    view = ("top-down" if name.startswith("topdown") else "portrait" if name.startswith("portrait")
            else "isometric" if name.startswith("isometric") else "side view")
    try:
        from .drafts import make_draft_image

        w, h = make_draft_image(name).size
        size = f"{w}x{h}".ljust(9)
    except Exception:  # noqa: BLE001 - the size is a nicety; the name is what matters
        size = ""
    return f"{size}{view}{facing}"


if __name__ == "__main__":
    sys.exit(main())
