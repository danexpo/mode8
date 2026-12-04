"""mode8.schema: The machine-readable Mode 8 v1 contract (`mode8 schema`).

:func:`build_schema` returns one JSON-friendly document describing every public surface:

* ``cli``        - every subcommand with its arguments, introspected from the real argparse parser;
* ``mcp``        - every MCP tool's input JSON Schema and the resources (read from the tool specs,
  so it works without the optional ``mcp`` SDK and never starts a server);
* ``exit_codes`` - the process exit codes (:mod:`mode8.exitcodes`);
* ``formats``    - export / autotile / UI / font formats with their stability, plus the quality
  report contract (metric keys stable, ``score`` experimental);
* ``project``    - the on-disk project format (``PROJECT_FORMAT_VERSION``, ``mode8.toml`` keys,
  the sidecar keys, layer-stack format);
* ``http``       - the Mode 8 Studio route table (a static table, kept in sync with the real
  Starlette app by ``tests/test_schema_contract.py``, so it needs no optional dependency);
* ``limits``     - every documented size / count cap (:mod:`mode8.limits`).

The document is deterministic (``json.dumps(..., sort_keys=True)``) and golden-tested against
``tests/golden/schema_v1.json``; regenerate that file after a reviewed surface change with
``MODE8_REGEN_GOLDEN=1 python -m unittest tests.test_schema_contract``.
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Callable

from . import __version__
from .errors import ERROR_EXTRAS, InputError
from .limits import MAX_BODY_BYTES, MAX_IMAGE_BODY_BYTES, limits_section

SCHEMA_VERSION = 1
SECTIONS = ("cli", "mcp", "exit_codes", "formats", "project", "http", "limits")

# ------------------------------------------------------------------------------------------- cli

_ACTION_KINDS = {
    "_StoreAction": "store",
    "_StoreTrueAction": "store_true",
    "_StoreFalseAction": "store_false",
    "_StoreConstAction": "store_const",
    "_AppendAction": "append",
    "_CountAction": "count",
    "_VersionAction": "version",
    "BooleanOptionalAction": "boolean_optional",
}


def _type_name(action: argparse.Action) -> str:
    kind = _ACTION_KINDS.get(type(action).__name__, type(action).__name__)
    if kind in ("store_true", "store_false", "boolean_optional", "version"):
        return "bool"
    if kind == "store_const":
        return "bool" if isinstance(action.const, bool) else type(action.const).__name__
    if kind == "count":
        return "int"
    fn = action.type
    if fn is None:
        return "str"
    name = getattr(fn, "__name__", type(fn).__name__)
    # cli.py converters: _positive_int -> positive_int, _parse_size -> size, _parse_margins -> margins.
    return name.lstrip("_").removeprefix("parse_")


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _argument(action: argparse.Action) -> dict:
    kind = _ACTION_KINDS.get(type(action).__name__, type(action).__name__)
    positional = not action.option_strings
    longs = [s for s in action.option_strings if s.startswith("--")]
    row: dict[str, Any] = {
        "name": action.dest if positional else (longs[0] if longs else action.option_strings[0]),
        "dest": action.dest,
        "kind": "positional" if positional else "option",
        "action": kind,
        "type": _type_name(action),
        "default": None if action.default is argparse.SUPPRESS else _jsonable(action.default),
        "choices": None if action.choices is None else [_jsonable(c) for c in action.choices],
        "required": bool(action.required) if not positional else action.nargs not in ("?", "*"),
        "help": action.help,
    }
    if not positional:
        row["flags"] = list(action.option_strings)
    if action.nargs is not None and action.nargs != 0:
        row["nargs"] = action.nargs if isinstance(action.nargs, str) else int(action.nargs)
    if kind == "store_const":
        row["const"] = _jsonable(action.const)
    if action.metavar is not None:
        row["metavar"] = action.metavar if isinstance(action.metavar, str) else list(action.metavar)
    return row


def subcommands_of(parser: argparse.ArgumentParser) -> bool:
    return any(isinstance(a, argparse._SubParsersAction) for a in parser._actions)


def _is_format_switch(action: argparse.Action) -> bool:
    """``--json`` / ``--human`` / ``-q`` ``--quiet``: global (accepted anywhere on the line), listed once under
    ``global_flags``."""
    return ((action.dest == "format" and set(action.option_strings) <= {"--json", "--human"})
            or (action.dest == "quiet" and set(action.option_strings) <= {"-q", "--quiet"}))


def _command(parser: argparse.ArgumentParser, help_text: str | None) -> dict:
    args: list[dict] = []
    subcommands: dict[str, dict] = {}
    top = parser.prog == "mode8"
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction):
            continue
        if not top and _is_format_switch(action):
            continue
        if isinstance(action, argparse._SubParsersAction):
            helps = {a.dest: a.help for a in action._choices_actions}
            for name, sub in action.choices.items():
                subcommands[name] = _command(sub, helps.get(name))
            continue
        args.append(_argument(action))
    out: dict[str, Any] = {"help": help_text, "arguments": args}
    if parser.description and parser.prog != "mode8":
        out["description"] = parser.description
    from .cli import COMMAND_EXAMPLES

    examples = COMMAND_EXAMPLES.get(parser.prog.removeprefix("mode8").strip())
    if examples and not subcommands_of(parser):
        out["examples"] = list(examples)
    groups = [
        [(_argument(a)["name"]) for a in g._group_actions]
        for g in parser._mutually_exclusive_groups
        if top or not all(_is_format_switch(a) for a in g._group_actions)
    ]
    if groups:
        out["mutually_exclusive"] = groups
    if subcommands:
        out["subcommands"] = subcommands
    return out


def cli_section() -> dict:
    """Every `mode8` subcommand and argument, introspected from :func:`mode8.cli._build_parser`."""
    from .cli import _build_parser

    parser = _build_parser()
    top = _command(parser, parser.description)
    return {
        "prog": parser.prog,
        "description": parser.description,
        "global_flags": top["arguments"],
        "commands": top["subcommands"],
        "command_count": len(top["subcommands"]),
        "output": {
            "stdout": "Every command except `mcp` and `studio` (long-running servers) prints exactly one JSON "
            "object on stdout when stdout is not a terminal (piped, redirected, captured) or with --json "
            "(or MODE8_FORMAT=json); diagnostics go to stderr. On a terminal (or --human) it prints a "
            "short human summary instead and errors go to stderr only; the JSON document is the contract.",
            "format": {"flags": {"--json": "json", "--human": "human"}, "env": "MODE8_FORMAT",
                       "values": ["human", "json"], "where": "anywhere on the command line (before a `--`); "
                       "the two are mutually exclusive",
                       "default": "human when stdout is a terminal, else json"},
            "quiet": {"flags": ["-q", "--quiet"], "where": "anywhere on the command line (before a `--`)",
                      "effect": "nothing is printed when the command exits 0 (no report, no progress line); a "
                      "failed check (exit 1) still prints its report and an error (exit 2 / 3) its message"},
            "width": {"env": "MODE8_WIDTH", "effect": "the column count the human output and --help are laid "
                      "out for (default: the terminal's width, else COLUMNS, else 80); with NO_COLOR set too, "
                      "the human output is byte-stable"},
            "progress": "On a terminal (stderr a TTY, human format, no --quiet) gen, inpaint, cast and setup "
            "show a self-updating status line on stderr (candidate, stage, sampler step, elapsed, ETA), "
            "redrawn every 0.5 s, and one line per finished candidate.",
            "project_defaults": "Run inside a project (a directory at or below a mode8.toml), --palette defaults "
            "to its default_palette (draft, gen, tile, autotile, ui without --source, fx, pixelize without --colors, "
            "lint, verify), gen sprites (no --size, --draft or non-sprite --art-type) to its default_size and "
            "--project-root (import, layers) to its root; the report then carries "
            "project_defaults {project_root, palette?, size?}.",
            "ok": {"ok": True, "...": "command report keys (check commands also report pass)"},
            "error": {"ok": False, "error": {"type": "<exception class name>", "msg": "<message>"}},
            "error_extra": {k: list(v) for k, v in ERROR_EXTRAS.items()},
            "input_error": {"ok": False, "error": {"type": "InputError", "msg": "<message>"},
                            "exit_code": 2},
            "usage_error": {"ok": False, "error": {"type": "UsageError", "msg": "<argparse message>",
                                                   "usage": "<usage line>"}},
        },
    }


# ------------------------------------------------------------------------------------------- mcp

def mcp_section() -> dict:
    """MCP tool input schemas + resources, read from `mode8.mcp_server` specs (no `mcp` SDK needed)."""
    try:
        from . import mcp_server

        specs = mcp_server._tool_specs()
        resources = {
            uri: {"name": r["name"], "description": r["description"], "mime_type": "application/json"}
            for uri, r in mcp_server.RESOURCES.items()
        }
    except Exception as exc:  # noqa: BLE001 - a broken optional surface must not break `mode8 schema`
        return {"available": False, "failure": {"type": type(exc).__name__, "msg": str(exc)}}
    return {
        "available": True,
        "server": mcp_server.SERVER_NAME,
        "command": "mode8 mcp",
        "transport": "stdio",
        "install": 'pip install "mode8[mcp]"',
        "tool_count": len(specs),
        "tools": {name: {"description": s["description"], "input_schema": _jsonable(s["schema"])}
                  for name, s in specs.items()},
        "resources": resources,
        "result": {
            "ok": {"ok": True, "tool": "<tool name>", "...": "tool report keys"},
            "error": {"ok": False, "tool": "<tool name>", "error": {"type": "<exception class name>",
                                                                    "msg": "<message>"}},
            "error_extra": {k: list(v) for k, v in ERROR_EXTRAS.items()},
            "input_error": "invalid arguments -- an unknown or missing argument, or a value that does not match "
            "the tool's input_schema (type, enum, range, items) -- report error.type InputError with error.param "
            "naming the argument; a missing input path reports NotFoundError with error.path",
            "unknown_tool": {"ok": False, "tool": "<tool name>", "error": {"type": "UnknownToolError",
                                                                           "msg": "<message>"}},
            "content": "one JSON TextContent block, plus base64 PNG ImageContent previews when images are produced",
        },
    }


# ------------------------------------------------------------------------------------ exit codes

def exit_codes_section() -> dict:
    from .exitcodes import DESCRIPTIONS, EXIT_CODES

    return {name: {"code": code, "description": DESCRIPTIONS[name]} for name, code in EXIT_CODES.items()}


# --------------------------------------------------------------------------------------- formats

def _quality_contract() -> dict:
    from PIL import Image

    from .quality import QUALITY_RULES, check_quality

    sample = check_quality(Image.new("RGBA", (1, 1)))
    keys = {k: ("experimental" if k == "score" else "stable") for k in sample}
    return {
        "rules": list(QUALITY_RULES),
        "result_keys": keys,
        "metrics": {k: "stable" for k in sample["metrics"]},
        "issue_keys": ["rule", "severity", "msg", "count", "pixels"],
        "score": {"stability": "experimental", "range": [0, 10],
                  "note": "advisory heuristic; its weighting may change in any release"},
    }


def formats_section() -> dict:
    from .autotile import AUTOTILE_FORMATS
    from .engines import format_stability
    from .export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS, GODOT_FORMATS
    from .font import FONT_EXPORT_FORMATS
    from .ui import UI_FORMATS

    engines = format_stability()
    export: dict[str, dict] = {}
    for fmt in EXPORT_FORMATS:
        if fmt in engines:
            export[fmt] = {"group": "engine", "stability": engines[fmt]}
        else:
            export[fmt] = {"group": "godot" if fmt in GODOT_FORMATS else "core", "stability": "stable"}
    return {
        "export": export,
        "export_default": list(DEFAULT_EXPORT_FORMATS),
        "autotile": {f: "stable" for f in AUTOTILE_FORMATS},
        "ui": {f: "stable" for f in UI_FORMATS},
        "font": {f: "stable" for f in FONT_EXPORT_FORMATS},
        "quality": _quality_contract(),
    }


# --------------------------------------------------------------------------------------- project

CONFIG_KEYS = {
    "name": "Project name (default: the directory name).",
    "version": "Project format version; a version newer than this Mode 8's format_version is refused "
    "(ProjectVersionError).",
    "default_palette": "Palette new assets use: a bundled palette name, a palette file path or a project "
    "palettes/<name>.gpl name (default: nes_crimson_hero).",
    "default_size": "Default new-asset size [width, height] (default: [64, 72]).",
    "comfy_url": "ComfyUI server URL. Used when neither --comfy-url (the comfy_url argument) nor the COMFY_URL "
    "environment variable is set (default: http://127.0.0.1:8188).",
    "comfy_start": "Opt-in command that (re)starts ComfyUI when a generation finds it dead or unreachable (run once "
    "per generation, then the render is retried). MODE8_COMFY_START overrides it; unset (the default), Mode 8 "
    "never starts a server.",
}

ASSET_FILES = {
    "master.png": "Canonical RGBA sprite (always equals the flattened layer stack).",
    "master.m8.json": "Provenance sidecar (see sidecar.keys).",
    "draft.png": "Optional 1x pose draft.",
    "parts.png": "Optional indexed part map.",
    "pins.png": "Optional pin mask (alpha >= 128 = hand-painted, pinned).",
    "rig.json": "Optional custom rig spec.",
    "layers/layers.json": 'Optional layer stack {"version": 1, "layers": [...]} plus layers/<file>.png.',
    "frames/<frame>.png": "Derived rig output (overrides composed in).",
    "overrides/<frame>.png": "Sparse per-frame hand edits (alpha 0 inherit, 1 erase, >= 2 paint).",
    "boxes.json": 'Optional hand-edited gameplay boxes {"schema": "mode8.boxes/1", "body"?, "frames": {frame: '
    '{"hurtbox"?, "hitbox"?}}} (absent = computed, null = none) that `mode8 export ASSET` and Studio exports apply '
    "over the computed boxes.",
}


def project_section() -> dict:
    from .project import (
        ACTORS,
        CONFIG_FILE,
        LAYERS_FORMAT_VERSION,
        MAX_LAYERS,
        META_DIR,
        PROJECT_FORMAT_VERSION,
        SIDECAR_FRAMES_KEYS,
        SIDECAR_KEYS,
        SIDECAR_SCHEMA,
    )

    return {
        "format_version": PROJECT_FORMAT_VERSION,
        "config_file": CONFIG_FILE,
        "config_keys": dict(CONFIG_KEYS),
        "version_policy": "A mode8.toml whose version is newer than format_version (or not a positive integer) "
        "raises ProjectVersionError; a missing version means the current format.",
        "meta_dir": META_DIR,
        "journal": f"{META_DIR}/history.jsonl",
        "snapshots": f"{META_DIR}/snapshots/<sha256>.<ext>",
        "actors": list(ACTORS),
        "asset_dir": "assets/<name>/",
        "asset_files": dict(ASSET_FILES),
        "sidecar": {"file": "assets/<name>/master.m8.json", "schema": SIDECAR_SCHEMA,
                    "keys": {k: dict(v) for k, v in SIDECAR_KEYS.items()},
                    "frames_keys": list(SIDECAR_FRAMES_KEYS)},
        "layers": {"file": "assets/<name>/layers/layers.json", "format_version": LAYERS_FORMAT_VERSION,
                   "max_layers": MAX_LAYERS},
    }


# ------------------------------------------------------------------------------------------ http

# (method, path) of every Mode 8 Studio route. Static so `mode8 schema` needs no `starlette`;
# tests/test_schema_contract.py checks it against `mode8.studio.create_app(...)` routes.
STUDIO_ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/"),
    ("GET", "/api/assets"),
    ("POST", "/api/assets"),
    ("POST", "/api/assets/import"),
    ("POST", "/api/assets/restore"),
    ("DELETE", "/api/assets/{name}"),
    ("GET", "/api/assets/{name}"),
    ("GET", "/api/assets/{name}/boxes"),
    ("PUT", "/api/assets/{name}/boxes"),
    ("POST", "/api/assets/{name}/draft"),
    ("POST", "/api/assets/{name}/duplicate"),
    ("POST", "/api/assets/{name}/export"),
    ("POST", "/api/assets/{name}/frames"),
    ("GET", "/api/assets/{name}/history"),
    ("GET", "/api/assets/{name}/image/{kind}"),
    ("GET", "/api/assets/{name}/layers"),
    ("POST", "/api/assets/{name}/layers"),
    ("POST", "/api/assets/{name}/layers/flatten"),
    ("POST", "/api/assets/{name}/layers/reorder"),
    ("DELETE", "/api/assets/{name}/layers/{layer_id}"),
    ("PATCH", "/api/assets/{name}/layers/{layer_id}"),
    ("POST", "/api/assets/{name}/layers/{layer_id}/duplicate"),
    ("POST", "/api/assets/{name}/layers/{layer_id}/merge-down"),
    ("GET", "/api/assets/{name}/lint"),
    ("POST", "/api/assets/{name}/lint"),
    ("POST", "/api/assets/{name}/lint-fix"),
    ("POST", "/api/assets/{name}/outline"),
    ("POST", "/api/assets/{name}/palette-swap"),
    ("POST", "/api/assets/{name}/parts"),
    ("GET", "/api/assets/{name}/pixels/{kind}"),
    ("PUT", "/api/assets/{name}/pixels/{kind}"),
    ("POST", "/api/assets/{name}/redo"),
    ("POST", "/api/assets/{name}/rename"),
    ("POST", "/api/assets/{name}/resize"),
    ("POST", "/api/assets/{name}/rig"),
    ("POST", "/api/assets/{name}/undo"),
    ("POST", "/api/assets/{name}/wrap-shift"),
    ("GET", "/api/doctor"),
    ("GET", "/api/exports/{name}"),
    ("GET", "/api/exports/{name}.zip"),
    ("POST", "/api/exports/{name}/open"),
    ("GET", "/api/exports/{name}/{filename}"),
    ("GET", "/api/info"),
    ("GET", "/api/jobs"),
    ("POST", "/api/jobs/animate"),
    ("POST", "/api/jobs/gen"),
    ("POST", "/api/jobs/inpaint"),
    ("GET", "/api/jobs/{job_id}"),
    ("POST", "/api/jobs/{job_id}/accept"),
    ("POST", "/api/jobs/{job_id}/cancel"),
    ("GET", "/api/jobs/{job_id}/candidate/{index:int}"),
    ("POST", "/api/jobs/{job_id}/retry"),
    ("GET", "/api/palettes"),
    ("POST", "/api/palettes/import"),
    ("DELETE", "/api/palettes/{name}"),
    ("PUT", "/api/palettes/{name}"),
    ("POST", "/api/project/starter"),
    ("GET", "/source"),
    ("GET", "/static/{path}"),
    ("WEBSOCKET", "/ws"),
)

# Mirrors mode8.studio.app constants (checked by tests/test_schema_contract.py).
STUDIO_DEFAULT_HOST = "127.0.0.1"
STUDIO_DEFAULT_PORT = 8420
STUDIO_TOKEN_HEADER = "X-Mode8-Token"
STUDIO_TOKEN_COOKIE = "mode8_token"


# The Studio body caps live in mode8.limits (mode8.studio.app uses the same constants).
STUDIO_MAX_BODY_BYTES = MAX_BODY_BYTES
STUDIO_MAX_IMAGE_BODY_BYTES = MAX_IMAGE_BODY_BYTES


# Body fields each mutating Studio route accepts (any other field is a 400 InputError); kept in sync with
# the live app by tests/test_schema_contract.py. The pixel PUT takes per-kind fields (STUDIO_PIXEL_BODY_FIELDS).
STUDIO_BODY_FIELDS: dict[str, tuple[str, ...]] = {
    "POST /api/assets": ("actor", "archetype", "art_type", "name", "palette", "size", "state", "style", "ui_kind"),
    "POST /api/assets/import": ("actor", "data_b64", "filename", "layers", "name", "palette"),
    "POST /api/assets/restore": ("actor", "token"),
    "DELETE /api/assets/{name}": ("actor", "expected_sha256"),
    "PUT /api/assets/{name}/boxes": ("actor", "body", "expected_sha256", "frames", "replace"),
    "POST /api/assets/{name}/draft": ("actor", "archetype", "expected_sha256", "palette", "size"),
    "POST /api/assets/{name}/duplicate": ("actor", "new_name"),
    "POST /api/assets/{name}/export": (
        "bevel", "emissive", "emissive_exclude", "emissive_min_chroma", "emissive_min_lightness", "extrude",
        "formats", "fps", "gif_scale", "gif_transparent", "guid_namespace", "levels", "palette", "pixels_per_unit",
        "power_of_two", "relief", "scene_kind", "strength"),
    "POST /api/assets/{name}/frames": (
        "actor", "animation", "fps", "frame", "index", "loop", "op", "source", "ticks", "to"),
    "POST /api/assets/{name}/layers": (
        "actor", "expected_sha256", "height", "index", "layer_id", "name", "opacity", "position", "rgba_b64",
        "visible", "width"),
    "POST /api/assets/{name}/layers/flatten": ("actor", "expected_sha256"),
    "POST /api/assets/{name}/layers/reorder": ("actor", "expected_sha256", "order"),
    "DELETE /api/assets/{name}/layers/{layer_id}": ("actor", "expected_sha256"),
    "PATCH /api/assets/{name}/layers/{layer_id}": ("actor", "expected_sha256", "name", "opacity", "visible"),
    "POST /api/assets/{name}/layers/{layer_id}/duplicate": ("actor", "expected_sha256"),
    "POST /api/assets/{name}/layers/{layer_id}/merge-down": ("actor", "expected_sha256"),
    "POST /api/assets/{name}/lint": (
        "actor", "check_interior_black", "expected_sha256", "fix", "metric", "on_layers", "quality"),
    "POST /api/assets/{name}/lint-fix": (
        "actor", "check_interior_black", "expected_sha256", "metric", "on_layers", "quality"),
    "POST /api/assets/{name}/outline": ("actor", "expected_sha256", "on_layers"),
    "POST /api/assets/{name}/palette-swap": ("actor", "dither", "expected_sha256", "metric", "palette"),
    "POST /api/assets/{name}/parts": ("actor", "facing", "mode", "rig"),
    "POST /api/assets/{name}/redo": ("actor",),
    "POST /api/assets/{name}/rename": ("actor", "new_name"),
    "POST /api/assets/{name}/resize": ("actor", "anchor", "expected_sha256", "height", "offset", "width"),
    "POST /api/assets/{name}/rig": ("actor", "facing", "rig", "use_parts"),
    "POST /api/assets/{name}/undo": ("actor", "keep_asset"),
    "POST /api/assets/{name}/wrap-shift": ("actor", "dx", "dy", "expected_sha256"),
    "POST /api/exports/{name}/open": (),
    "POST /api/jobs/animate": ("animation", "asset", "fps", "n", "passes", "preset", "prompt", "seed"),
    "POST /api/jobs/gen": (
        "art_type", "asset", "bg", "colors", "dither", "metric", "min_pose_match", "n", "outline_black", "passes",
        "preset", "prompt", "prompt_mode", "ref_asset", "seed", "tile_x", "tile_y", "use_draft"),
    "POST /api/jobs/inpaint": (
        "asset", "height", "mask_b64", "mask_png_b64", "mask_rect", "n", "outline_black", "preset", "prompt",
        "respect_pins", "seed", "width"),
    "POST /api/jobs/{job_id}/accept": ("actor", "expected_sha256", "index", "on_layers", "respect_pins"),
    "POST /api/jobs/{job_id}/cancel": (),
    "POST /api/jobs/{job_id}/retry": ("passes", "seed"),
    "POST /api/palettes/import": ("name", "text", "title"),
    "DELETE /api/palettes/{name}": ("force",),
    "PUT /api/palettes/{name}": ("colors", "title"),
    "POST /api/project/starter": ("force", "template"),
}
STUDIO_PIXEL_BODY_FIELDS: dict[str, tuple[str, ...]] = {
    "draft": ("actor", "expected_sha256", "height", "rgba_b64", "width"),
    "frame": ("actor", "expected_sha256", "height", "rgba_b64", "width"),
    "layer": ("actor", "expected_layer_sha256", "expected_sha256", "height", "rgba_b64", "update_pins", "width"),
    "master": ("actor", "expected_sha256", "height", "on_layers", "rgba_b64", "update_pins", "width"),
    "parts": ("actor", "expected_sha256", "height", "parts_b64", "rgba_b64", "width"),
    "pins": ("actor", "expected_sha256", "height", "rgba_b64", "width"),
}

def _studio_body_caps() -> dict:
    return {"default": STUDIO_MAX_BODY_BYTES,
            "image_routes": STUDIO_MAX_IMAGE_BODY_BYTES,
            "image_route_list": ["PUT /api/assets/{name}/pixels/{kind}", "POST /api/assets/{name}/layers",
                                 "POST /api/jobs/inpaint"]}


def http_section() -> dict:
    routes = sorted(STUDIO_ROUTES, key=lambda r: (r[1], r[0]))
    return {
        "server": "mode8 studio",
        "install": 'pip install "mode8[studio]"',
        "default_host": STUDIO_DEFAULT_HOST,
        "default_port": STUDIO_DEFAULT_PORT,
        "auth": {
            "applies_to": ["/api/*", "/ws"],
            "header": STUDIO_TOKEN_HEADER,
            "query": "token",
            "cookie": STUDIO_TOKEN_COOKIE,
            "host_check": "non-loopback Host / Origin headers are rejected (403) unless allowed via --allow-host",
        },
        "routes": [{"method": m, "path": p} for m, p in routes],
        "route_count": len(routes),
        "ok": "every JSON object response carries \"ok\": true",
        "errors": {
            "body": {"ok": False, "error": {"type": "<exception class name>", "msg": "<message>"}},
            "error_extra": {k: list(v) for k, v in ERROR_EXTRAS.items()},
            "studio_error_types": {"AuthError": "401 missing/invalid token", "ForbiddenError": "403 host / origin",
                                   "NotFoundError": "404 unknown route, asset, layer, job, palette or file",
                                   "MethodNotAllowedError": "405 wrong method for the route",
                                   "PayloadTooLargeError": "413 body over the route's byte cap (with limit)",
                                   "UnsupportedMediaTypeError": "415 body Content-Type is not application/json",
                                   "PaletteInUseError": "409, with used_by",
                                   "AssetExistsError": "409, with asset / path",
                                   "NothingToUndoError": "400, with asset / can_undo / can_redo",
                                   "NothingToRedoError": "400, with asset / can_undo / can_redo"},
            "status": {"400": "invalid input (InputError: a bad value, an unknown body field, an invalid JSON "
                       "body)", "401": "missing/invalid token", "403": "forbidden host or origin",
                       "404": "not found (NotFoundError: route, asset, layer, job, palette, file)",
                       "405": "method not allowed", "409": "conflict (ConflictError, LayeredAssetError, "
                       "AssetExistsError, FileExistsError, ProjectVersionError, PaletteInUseError)", "413": "request body too large",
                       "415": "unsupported media type",
                       "500": "unexpected error (type = the exception class, msg = its message; never a traceback)"},
        },
        "request_body": {
            "content_type": "application/json (a JSON object); every mutating route refuses unknown fields "
            "with 400 InputError",
            "max_bytes": _studio_body_caps(),
            "fields": {k: list(v) for k, v in STUDIO_BODY_FIELDS.items()},
            "pixel_fields": {f"PUT /api/assets/{{name}}/pixels/{kind}": list(v)
                             for kind, v in STUDIO_PIXEL_BODY_FIELDS.items()},
        },
        "websocket_events": ["asset_list_changed", "file_changed", "hello", "job_complete", "job_error", "job_progress",
                             "palette_changed", "pong"],
    }


# ------------------------------------------------------------------------------------- document

_BUILDERS: dict[str, Callable[[], dict]] = {
    "cli": cli_section,
    "mcp": mcp_section,
    "exit_codes": exit_codes_section,
    "formats": formats_section,
    "project": project_section,
    "http": http_section,
    "limits": limits_section,
}


def build_schema(sections: list[str] | tuple[str, ...] | str | None = None) -> dict:
    """The schema document (all sections, or only `sections`), normalized to plain JSON types."""
    if sections is None:
        wanted = list(SECTIONS)
    else:
        wanted = [sections] if isinstance(sections, str) else list(sections)
        bad = [s for s in wanted if s not in _BUILDERS]
        if bad:
            raise InputError(f"unknown schema section(s) {', '.join(bad)}; choose from {', '.join(SECTIONS)}")
    doc: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "mode8_version": __version__, "sections": wanted}
    for name in wanted:
        doc[name] = _BUILDERS[name]()
    return _jsonable(doc)


def dumps_schema(doc: dict, indent: int | None = None) -> str:
    """Deterministic JSON text of a schema document (sorted keys)."""
    return json.dumps(doc, sort_keys=True, indent=indent, ensure_ascii=False)


__all__ = ["SCHEMA_VERSION", "SECTIONS", "STUDIO_ROUTES", "build_schema", "dumps_schema"]
