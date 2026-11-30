"""mode8.contract: Render the Mode 8 v1 stability contract (``docs/CONTRACT.md``) from ``mode8 schema``.

Usage::

    python -m mode8.contract                 # print the Markdown on stdout
    python -m mode8.contract --write PATH    # write it to PATH (e.g. docs/CONTRACT.md)
    python -m mode8.contract --check PATH    # exit 1 if PATH differs from the rendered text

The surface tables (CLI, MCP, Studio HTTP, exit codes, errors, limits, formats, project format) come
from :func:`mode8.schema.build_schema`; the Python API section from ``mode8.__all__`` via
:mod:`inspect`. The policy prose lives here, next to the renderer, so the document is reproducible.
``tests/test_contract_doc.py`` fails when ``docs/CONTRACT.md`` is out of sync with this output.
"""
from __future__ import annotations

import argparse
import inspect
import sys
from pathlib import Path
from typing import Any

from .schema import build_schema

# Files each export format writes for `--name <name>` (in addition to what it shares with other formats).
EXPORT_FILES: dict[str, str] = {
    "atlas": "`<name>_atlas.png`, `<name>_atlas.json`",
    "godot": "`<name>.tres` (+ `<name>_atlas.png`)",
    "gif": "`<name>.gif` (the idle or first loop), `<name>_<anim>.gif` per animation",
    "godot_scene": "`<name>.tscn` (+ `<name>.tres`, `<name>_atlas.png`; a character scene also `mode8_actor.gd`)",
    "normal": "`<name>_atlas_n.png`, `<name>_lit.tres`, `<name>_lit_frames.tres` (+ `<name>_atlas.png`)",
    "emission": "`<name>_atlas_e.png`, `<name>_emission.gdshader`, `<name>_emission.tres` (+ `<name>_atlas.png`)",
    "pixi": "`<name>_pixi.json` (+ `<name>_atlas.png`, `<name>_atlas.json`)",
    "phaser": "`<name>_phaser_atlas.json`, `<name>_phaser_anims.json` (+ `<name>_atlas.png`, `<name>_atlas.json`)",
    "love2d": "`<name>.lua`, `mode8_sprite.lua` (the MIT runtime helper) (+ `<name>_atlas.png`, `<name>_atlas.json`)",
    "css": "`<name>.css`, `<name>_demo.html` (+ `<name>_atlas.png`, `<name>_atlas.json`)",
    "indexed": "`<name>_indexed.png`, `<name>.hex` (+ `<name>_atlas.png`, `<name>_atlas.json`)",
    "unity": "`<name>_atlas.png.meta`, `<name>_<anim>.anim` + `<name>_<anim>.anim.meta` per animation, "
    "`<name>.controller` + `<name>.controller.meta` (+ `<name>_atlas.png`, `<name>_atlas.json`)",
}
OTHER_FILES: dict[str, str] = {
    "autotile": "`<name>_autotile.png`, `<name>_autotile.json`, `<name>_base.png`; `godot`: `<name>.tres`; "
    "`tiled`: `<name>.tsx`",
    "ui": "`<name>_<piece>.png` per piece (`png`), `<name>_ui.json` (`json`), `<name>_<piece>_stylebox.tres` + "
    "`<name>_<piece>_texture.tres` (icon pieces) + `<name>_button_focus_stylebox.tres` + `<name>_theme.tres` + "
    "`<name>_health_bar.tscn` + `<name>_preview.tscn` (`godot`); with the builtin font also `<name>_font.png` + "
    "`<name>_font.fnt`; `--preview PNG` writes a mock screen",
    "font": "`<name>.png` (`png`), `<name>.fnt` (`fnt`, AngelCode BMFont text with kerning pairs), `<name>_font.json` "
    "(`json`)",
}
# What each `--formats` value is for, in a few words (`mode8 list formats`), per command.
FORMAT_ABOUT: dict[str, dict[str, str]] = {
    "export": {
        "atlas": "packed atlas PNG + frames and animations JSON",
        "godot": "Godot 4 SpriteFrames for an AnimatedSprite2D",
        "gif": "a preview GIF per animation",
        "godot_scene": "Godot 4 scene: sprite, collision body, hit and hurt boxes",
        "normal": "normal-map atlas + lit Godot resources for 2D lights",
        "emission": "emission atlas + a glow shader for Godot",
        "pixi": "PixiJS v7 / v8 Spritesheet JSON",
        "phaser": "Phaser 3 atlas JSON with anchors + animations JSON",
        "love2d": "LÖVE Lua module: frames, quads and animations, + the mode8_sprite.lua player",
        "css": "CSS sprite classes + a demo page, no script",
        "indexed": "palette-indexed PNG (index 0 transparent) + .hex palette",
        "unity": "Unity .meta that slices the atlas into sprites, AnimationClips + an AnimatorController",
    },
    "autotile": {
        "godot": "Godot 4 TileSet: a terrain with peering bits + physics",
        "tiled": "Tiled .tsx tileset with a Wang set",
    },
    "ui": {
        "png": "one PNG per 9-slice piece",
        "json": "manifest: every piece with its 9-slice margins",
        "godot": "Godot 4 StyleBoxes, a Theme with the font and every control, health bar and preview scenes",
    },
    "font": {
        "png": "glyph atlas PNG",
        "fnt": "AngelCode BMFont text (Godot, Phaser, LÖVE, ...)",
        "json": "glyph metrics JSON",
    },
}
# Files each `autotile` / `ui` / `font` format writes (export formats: EXPORT_FILES).
FORMAT_FILES: dict[str, dict[str, str]] = {
    "autotile": {"godot": "`<name>.tres`", "tiled": "`<name>.tsx`"},
    "ui": {"png": "`<name>_<piece>.png`", "json": "`<name>_ui.json`",
           "godot": "`<name>_<piece>_stylebox.tres`, `<name>_theme.tres`, `<name>_health_bar.tscn`, "
                    "`<name>_preview.tscn`"},
    "font": {"png": "`<name>.png`", "fnt": "`<name>.fnt`", "json": "`<name>_font.json`"},
}
# Files a command writes whatever `--formats` says.
ALWAYS_FILES: dict[str, str] = {
    "autotile": "`<name>_autotile.png`, `<name>_autotile.json`, `<name>_base.png`",
}


def format_catalog() -> dict[str, dict]:
    """Every ``--formats`` value per command: ``{command: {"default": [...], "always": files | None,
    "formats": {format: {"about", "files", "stability", "default"}}}}`` (`mode8 list formats`)."""
    from .schema import formats_section

    sec = formats_section()
    defaults = {"export": list(sec["export_default"]), "autotile": list(sec["autotile"]), "ui": list(sec["ui"]),
                "font": list(sec["font"])}
    out: dict[str, dict] = {}
    for cmd, about in FORMAT_ABOUT.items():
        rows: dict[str, dict] = {}
        for fmt in sec[cmd]:
            entry = sec[cmd][fmt]
            stability = entry.get("stability", "stable") if isinstance(entry, dict) else str(entry)
            files = EXPORT_FILES.get(fmt, "") if cmd == "export" else FORMAT_FILES.get(cmd, {}).get(fmt, "")
            rows[fmt] = {"about": about.get(fmt, ""), "files": files.replace("`", ""), "stability": stability,
                         "default": fmt in defaults[cmd]}
        always = ALWAYS_FILES.get(cmd)
        out[cmd] = {"default": defaults[cmd], "always": always.replace("`", "") if always else None,
                    "formats": rows}
    return out


# Error type -> (CLI exit code, Studio HTTP status, meaning).
ERROR_TYPES: dict[str, tuple[str, str, str]] = {
    "UsageError": ("2", "-", "invalid command line (argparse); the CLI also prints `error.usage`"),
    "InputError": ("2", "400", "an invalid user-supplied value; `error.param` names the parameter when known"),
    "NotFoundError": ("2", "404", "a named file, project, asset, layer, job or palette does not exist "
                      "(an InputError)"),
    "NothingToUndoError": ("2", "400", "undo with nothing to undo (an InputError)"),
    "NothingToRedoError": ("2", "400", "redo with nothing to redo (an InputError)"),
    "AssetExistsError": ("2", "409", "creating or importing an asset whose name is already taken (an InputError, "
                         "also a Python FileExistsError)"),
    "ConflictError": ("3", "409", "optimistic-concurrency failure: the file changed since it was read"),
    "LayeredAssetError": ("3", "409", "a flat-master write on an asset with a layer stack"),
    "ProjectVersionError": ("3", "409", "`mode8.toml` declares a newer (or invalid) project format"),
    "BackendError": ("3", "500", "ComfyUI is unreachable or stopped answering before any candidate finished "
                     "(`mode8 gen` / `inpaint` / `cast`, `mode8_gen`; a Studio job reports it as its `failure`); "
                     "the hint says how to start it again"),
    "UnknownToolError": ("-", "-", "MCP only: the tool name does not exist"),
    "<other exception class>": ("3", "500", "a runtime / backend failure (IO, ComfyUI, unexpected); never a "
                                "traceback"),
}


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _code(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "`true`" if value else "`false`"
    if isinstance(value, (list, tuple)):
        return ", ".join(f"`{v}`" for v in value)
    return f"`{value}`"


def _bytes(n: int) -> str:
    return f"{n} bytes ({n / 1048576:g} MiB)"


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out


# ------------------------------------------------------------------------------------- json schema

def _jtype(s: dict) -> str:
    if "anyOf" in s:
        return " | ".join(_jtype(x) for x in s["anyOf"])
    t = s.get("type")
    if isinstance(t, list):
        parts = [_jtype({**s, "type": x}) for x in t]
        return " | ".join(parts)
    if t == "array":
        return f"{_jtype(s.get('items', {}))}[]" if s.get("items") else "array"
    return t or "any"


def _constraints(s: dict) -> str:
    bits = []
    for src in [s, *s.get("anyOf", [])]:
        if "enum" in src:
            bits.append("one of " + ", ".join(f"`{v}`" for v in src["enum"] if v is not None))
        if "items" in src and isinstance(src["items"], dict) and "enum" in src["items"]:
            bits.append("items one of " + ", ".join(f"`{v}`" for v in src["items"]["enum"]))
        for key, label in (("minimum", ">="), ("exclusiveMinimum", ">"), ("maximum", "<=")):
            if key in src:
                bits.append(f"{label} {src[key]}")
        if "minItems" in src and src.get("type") == "array":
            lo, hi = src["minItems"], src.get("maxItems", "")
            bits.append(f"{lo} items" if lo == hi else f"{lo}..{hi} items")
    return "; ".join(dict.fromkeys(bits))


# ------------------------------------------------------------------------------------------ sections

def _header(doc: dict) -> list[str]:
    return [
        "# Mode 8 Stability Contract",
        "",
        "<!-- Generated by `python -m mode8.contract --write docs/CONTRACT.md` from `mode8 schema`. Do not edit "
        "by hand; tests/test_contract_doc.py fails when this file is out of date. -->",
        "",
        f"Rendered for Mode 8 **{doc['mode8_version']}** (schema version {doc['schema_version']}). The "
        "machine-readable source of truth is `mode8 schema` (one JSON document; `--section "
        + "|".join(doc["sections"]) + "`): everything below is generated from it.",
        "",
        "## What the contract covers",
        "",
        "Everything listed in this document is the **public contract**: tests pin it, and every change to it "
        "is announced in the CHANGELOG (see [Versioning](#versioning-and-deprecation-policy)):",
        "",
        "- **CLI**: subcommand names, flag names, their types, defaults and choices; the one-JSON-object-on-"
        "stdout rule (`--json`, the default when piped); the success / error document shapes; exit codes.",
        "- **Errors**: the envelope `{\"ok\": false, \"error\": {\"type\", \"msg\", ...extras}}`, the error type "
        "names and their documented extras, on every surface.",
        "- **MCP**: tool names, parameter names, types, defaults, enums and ranges; result shapes; resources.",
        "- **Studio HTTP**: routes (method + path), request body fields, response shapes, status codes, auth, "
        "body caps and WebSocket event names.",
        "- **Python API**: the names in `mode8.__all__`, their parameter names and defaults, the exception "
        "classes and their attributes.",
        "- **Files**: output file names and formats per export format, manifest keys, the project format "
        "(`mode8.toml`, asset layout, sidecar keys, layer stack, journal).",
        "- **Limits**: the documented caps (a limit may be raised in a minor release, never lowered).",
        "",
        "Report key sets of every command / tool / route are pinned by `tests/golden/outputs_v1.json`; the "
        "input surface by `tests/golden/schema_v1.json` (see [Goldens](#goldens-and-review)).",
        "",
        "Not part of the contract: human-readable text (help strings, `msg` wording, warnings), the exact "
        "pixels Mode 8 generates (they are deterministic per version, but may improve), log output on "
        "stderr, private names (a leading `_`) and modules / functions not listed here, the Studio's page layout, "
        "and anything marked **experimental**.",
        "",
        "## Experimental",
        "",
        "These may change in any minor release (they are marked in `mode8 schema`):",
        "",
    ] + _experimental(doc) + [""]


def _experimental(doc: dict) -> list[str]:
    out = []
    formats = doc.get("formats", {})
    for fmt, info in sorted(formats.get("export", {}).items()):
        if info["stability"] == "experimental":
            out.append(f"- Export format `{fmt}` ({info['group']}): {EXPORT_FILES.get(fmt, '')}.")
    score = formats.get("quality", {}).get("score")
    if score:
        out.append(f"- The quality `score` ({score['range'][0]}..{score['range'][1]}; {score['note']}). The "
                   "quality metric keys, `rules`, `issues` and `pass` are stable; the `score_experimental` flag "
                   "itself is stable.")
    return out


def _versioning() -> list[str]:
    return [
        "## Versioning and deprecation policy",
        "",
        "- **Patch** (x.y.Z): bug fixes only. A fix may make a previously crashing or mis-reported input "
        "return the documented error.",
        "- **Minor** (x.Y.0): new subcommands, flags, MCP tools / parameters, Studio routes / body fields, "
        "report keys, export formats, error extras, higher limits. New optional parameters default to the "
        "old behaviour unless the change is listed as breaking. Clients must ignore unknown report keys.",
        "- **Breaking changes** are made when the quality of the output or the clarity of the interface "
        "requires them (the 1.0 surface was revised this way). Each one is listed in the CHANGELOG under "
        "*Breaking changes* as `old -> new`, with its BC id. A removed or renamed CLI flag keeps answering "
        "with a usage error that names its replacement (`error.suggestions`, `error.hint`); a removed MCP "
        "parameter is an `InputError` naming the parameter. Where a replacement exists side by side, the old "
        "name is first **deprecated** (it keeps working, its help says `deprecated`, a warning goes to stderr "
        "or `warnings`).",
        "- What never changes without a new major version: the error envelope, the exit codes, and the "
        "one-name-per-concept rule (a CLI flag is the kebab-case of its MCP parameter).",
        "- An experimental item can change in any release (CHANGELOG *Changed*); promoting it to stable "
        "is additive.",
        "",
    ]


def _exit_codes(doc: dict) -> list[str]:
    rows = sorted(doc["exit_codes"].items(), key=lambda kv: kv[1]["code"])
    out = ["## Exit codes", "", "`mode8.exitcodes` (`OK`, `CHECK_FAILED`, `USAGE`, `RUNTIME`):", ""]
    out += _table(["Code", "Name", "Meaning"], [[f"`{v['code']}`", f"`{k}`", v["description"]] for k, v in rows])
    out += ["", "Every command that can exit 1 reports a top-level `\"pass\": false`. A failure *inside* a "
            "success document (a doctor probe, a job, a gen candidate) is reported as "
            "`\"failure\": {\"type\", \"msg\"}` (or `null`), never as `error`: the `error` key only ever "
            "holds the envelope.", ""]
    return out


def _errors(doc: dict) -> list[str]:
    extras = doc["cli"]["output"]["error_extra"]
    out = ["## Error envelope and error types", "",
           "Every error on every surface (CLI stdout, MCP tool results, Studio HTTP bodies) is:", "",
           "```json", '{"ok": false, "error": {"type": "<ErrorType>", "msg": "<message>", "...": "extras"}}', "```",
           "", "MCP results also carry `\"tool\": \"<tool name>\"`. Every success document carries `\"ok\": true`. "
           "Messages and string extras are clipped to 1000 characters.", ""]
    rows = []
    for name, (code, status, meaning) in ERROR_TYPES.items():
        extra = ", ".join(f"`{x}`" if " " not in x else x for x in extras.get(name, []))
        rows.append([f"`{name}`" if not name.startswith("<") else name, code, status, meaning, extra])
    out += _table(["Type", "CLI exit", "HTTP", "Meaning", "Extras"], rows)
    studio = doc.get("http", {}).get("errors", {}).get("studio_error_types", {})
    if studio:
        out += ["", "Studio-only error types:", ""]
        out += _table(["Type", "Status / extras"], [[f"`{k}`", v] for k, v in sorted(studio.items())])
    out.append("")
    return out


def _cli(doc: dict) -> list[str]:
    cli = doc["cli"]
    out = ["## CLI", "", f"`{cli['prog']}` has **{cli['command_count']} subcommands**. "
           + cli["output"]["stdout"], ""]
    out += ["Global flags: " + ", ".join(f"`{a['name']}`" for a in cli["global_flags"]) + ".", ""]

    def render(path: str, cmd: dict) -> None:
        out.append(f"### `mode8 {path}`")
        out.append("")
        if cmd.get("help"):
            out.extend([_cell(cmd["help"]), ""])
        if cmd["arguments"]:
            rows = []
            for a in cmd["arguments"]:
                name = f"`{a['name']}`" if a["kind"] == "positional" else ", ".join(f"`{f}`" for f in a["flags"])
                default = "" if a["action"] in ("store_true", "store_false") and a["default"] in (False, True) \
                    else _code(a["default"])
                rows.append([name, a["type"], "yes" if a["required"] else "", default, _code(a["choices"])])
            out.extend(_table(["Argument", "Type", "Required", "Default", "Choices"], rows))
            out.append("")
        for group in cmd.get("mutually_exclusive", []):
            out.extend(["Mutually exclusive: " + ", ".join(f"`{g}`" for g in group) + ".", ""])
        for sub_name, sub in cmd.get("subcommands", {}).items():
            render(f"{path} {sub_name}", sub)

    for name, cmd in cli["commands"].items():
        render(name, cmd)
    return out


def _mcp(doc: dict) -> list[str]:
    mcp = doc["mcp"]
    if not mcp.get("available"):
        return ["## MCP", "", "(MCP specs unavailable when this document was rendered.)", ""]
    out = ["## MCP tools", "", f"`{mcp['command']}` ({mcp['transport']}; `{mcp['install']}`) serves "
           f"**{mcp['tool_count']} tools**. Every tool's `input_schema` refuses unknown arguments "
           "(`additionalProperties: false`); an invalid argument is an `InputError` with `error.param`.", ""]
    out += ["Resources:", ""]
    out += _table(["URI", "Content"], [[f"`{uri}`", r["description"]] for uri, r in sorted(mcp["resources"].items())])
    out.append("")
    for name, tool in mcp["tools"].items():
        schema = tool["input_schema"]
        required = set(schema.get("required", []))
        out += [f"### `{name}`", ""]
        rows = []
        for pname, ps in schema.get("properties", {}).items():
            rows.append([f"`{pname}`", _jtype(ps), "yes" if pname in required else "",
                         _code(ps["default"]) if "default" in ps else "", _constraints(ps)])
        out += _table(["Parameter", "Type", "Required", "Default", "Constraints"], rows) if rows else \
            ["(no parameters)"]
        out.append("")
    return out


def _http(doc: dict) -> list[str]:
    http = doc["http"]
    body = http["request_body"]
    caps = body["max_bytes"]
    image_routes = set(caps["image_route_list"])
    fields = body["fields"]
    out = ["## Studio HTTP", "",
           f"`{http['server']}` (`{http['install']}`) listens on {http['default_host']}:{http['default_port']} "
           f"and serves **{http['route_count']} routes**. {http['ok'][0].upper() + http['ok'][1:]}.", "",
           f"Auth: `/api/*` and `/ws` need the session token (header `{http['auth']['header']}`, query "
           f"`{http['auth']['query']}` or cookie `{http['auth']['cookie']}`); {http['auth']['host_check']}.", "",
           f"Request bodies: {body['content_type']}. Body cap: {_bytes(caps['default'])} "
           f"({_bytes(caps['image_routes'])} on the image routes); larger bodies are refused with 413.", ""]
    rows = []
    for r in http["routes"]:
        key = f"{r['method']} {r['path']}"
        if key in fields:
            bf = _code(fields[key]) or "(empty object)"
        elif key.startswith("PUT /api/assets/{name}/pixels"):
            bf = "per kind, see below"
        else:
            bf = ""
        rows.append([f"`{r['method']}`", f"`{r['path']}`", bf, "image" if key in image_routes else ""])
    out += _table(["Method", "Path", "Body fields", "Cap"], rows)
    out += ["", "`PUT /api/assets/{name}/pixels/{kind}` body fields per kind:", ""]
    out += _table(["Kind", "Body fields"],
                  [[f"`{k.rsplit('/', 1)[1]}`", _code(v)] for k, v in sorted(body["pixel_fields"].items())])
    out += ["", "Status codes:", ""]
    out += _table(["Status", "Meaning"], [[f"`{k}`", v] for k, v in sorted(http["errors"]["status"].items())])
    out += ["", "WebSocket `/ws` events: " + _code(http["websocket_events"]) + ".", ""]
    return out


def _limits(doc: dict) -> list[str]:
    lim = doc["limits"]
    out = ["## Limits", "", f"`mode8.limits`. {lim['error']} {lim['policy']}", ""]
    out += _table(["Limit", "Value", "Applies to"],
                  [[f"`{k}`", v["value"], v["applies_to"]] for k, v in lim["values"].items()])
    out.append("")
    return out


def _formats(doc: dict) -> list[str]:
    f = doc["formats"]
    out = ["## File formats and names", "",
           "`mode8 export --formats` (default: " + _code(f["export_default"]) + "); `<name>` is the export "
           "name (`--name`, default `sprite`):", ""]
    out += _table(["Format", "Group", "Stability", "Files"],
                  [[f"`{k}`", v["group"], v["stability"], EXPORT_FILES.get(k, "")] for k, v in f["export"].items()])
    out += ["", "Other generators:", ""]
    rows = []
    for gen in ("autotile", "ui", "font"):
        stab = ", ".join(f"`{k}` {v}" for k, v in f[gen].items())
        rows.append([f"`mode8 {gen}`", stab, OTHER_FILES[gen]])
    out += _table(["Command", "Formats", "Files"], rows)
    q = f["quality"]
    out += ["", "Manifest versioning: `<name>_ui.json` and `<name>_font.json` carry `format_version` (int, their "
            "own format) and `mode8_version` (the app); atlas JSON keeps TexturePacker's `meta.app` / "
            "`meta.version`; the layer stack `layers.json` carries `version`; the project `mode8.toml` carries "
            "`version` (below). A format version only increases in a major release, unless the change is "
            "additive.", "",
            "Quality report (`mode8 lint --quality`, `check_quality`): rules " + _code(q["rules"]) + "; keys "
            + ", ".join(f"`{k}` ({v})" for k, v in q["result_keys"].items()) + "; issue keys "
            + _code(q["issue_keys"]) + ".", ""]
    return out


def _project(doc: dict) -> list[str]:
    p = doc["project"]
    out = ["## Project format", "",
           f"Project format version **{p['format_version']}**, config file `{p['config_file']}`. "
           f"{p['version_policy']}", ""]
    out += _table(["`mode8.toml` key", "Meaning"], [[f"`{k}`", v] for k, v in p["config_keys"].items()])
    out += ["", f"Assets live in `{p['asset_dir']}`:", ""]
    out += _table(["File", "Meaning"], [[f"`{k}`", v] for k, v in p["asset_files"].items()])
    sc = p["sidecar"]
    out += ["", f"Sidecar `{sc['file']}` (`schema` = `{sc['schema']}`):", ""]
    out += _table(["Key", "Kind", "Meaning"], [[f"`{k}`", v["kind"], v["description"]] for k, v in sc["keys"].items()])
    out += ["", "`frames` record keys: " + _code(sc["frames_keys"]) + ".", "",
            f"Layer stack: `{p['layers']['file']}`, format version {p['layers']['format_version']}, at most "
            f"{p['layers']['max_layers']} layers. Journal: `{p['journal']}`; snapshots: `{p['snapshots']}`; "
            f"actors: {_code(p['actors'])}.", ""]
    return out


def _python_api() -> list[str]:
    import mode8
    from .project import Mode8Project

    def sig(obj) -> str:
        params = []
        for prm in inspect.signature(obj).parameters.values():
            if prm.name == "self":
                continue
            text = prm.name
            if prm.kind is prm.VAR_POSITIONAL:
                text = "*" + text
            elif prm.kind is prm.VAR_KEYWORD:
                text = "**" + text
            if prm.default is not prm.empty:
                text += "=" + repr(prm.default)
            params.append((prm.kind, text))
        out, star = [], False
        for kind, text in params:
            if kind is inspect.Parameter.KEYWORD_ONLY and not star:
                out.append("*")
                star = True
            out.append(text)
        return "(" + ", ".join(out) + ")"

    out = ["## Python API", "",
           "`import mode8` is light (names resolve lazily; it never imports the optional `mcp` / `starlette` / "
           "`uvicorn` extras). The stable names are `mode8.__all__`; keyword names and defaults are part of the "
           "contract (positional order only up to the first optional parameter).", "", "Functions:", ""]
    rows, classes = [], []
    for name in mode8.__all__:
        if name == "__version__":
            continue
        obj = getattr(mode8, name)
        if inspect.isclass(obj):
            classes.append((name, obj))
        else:
            rows.append([f"`{name}{sig(obj)}`", f"`{obj.__module__}`"])
    out += _table(["Signature", "Module"], rows)
    out += ["", "Exceptions (all importable from `mode8` and `mode8.errors`):", ""]
    exc_rows = []
    for name, cls in classes:
        if issubclass(cls, BaseException):
            exc_rows.append([f"`{name}`", f"`{cls.__mro__[1].__name__}`"])
    out += _table(["Class", "Base"], exc_rows)
    methods = [m for m, v in sorted(vars(Mode8Project).items())
               if not m.startswith("_") and callable(v)]
    out += ["", f"`Mode8Project{sig(Mode8Project)}` public methods:", ""]
    out += _table(["Method"], [[f"`{m}{sig(getattr(Mode8Project, m))}`"] for m in methods])
    out += ["", "`mode8.__version__` is the release version string (`" + mode8.__version__ + "`).", ""]
    return out


def _goldens() -> list[str]:
    return [
        "## Goldens and review",
        "",
        "- `tests/golden/schema_v1.json` pins the whole `mode8 schema` document (CLI arguments, MCP input "
        "schemas, exit codes, formats, project format, Studio routes / bodies, limits).",
        "- `tests/golden/outputs_v1.json` pins the recursive key sets and value types of every offline CLI "
        "command's report, representative MCP results and every Studio route's response.",
        "- `docs/CONTRACT.md` (this file) is rendered from the schema and checked by "
        "`tests/test_contract_doc.py`.",
        "",
        "A surface change makes these tests fail. To accept a reviewed change:",
        "",
        "```sh",
        "MODE8_REGEN_GOLDEN=1 python -m unittest tests.test_schema_contract tests.test_contract_v1",
        "python -m mode8.contract --write docs/CONTRACT.md",
        "git diff tests/golden docs/CONTRACT.md   # review: additive only, unless this is a major release",
        "```",
        "",
        "The reviewer checks that the diff only adds keys / parameters / routes / formats (minor) or fixes a "
        "bug (patch); a removal, rename or type change needs a deprecation release first and a major "
        "version bump, and is listed in the CHANGELOG.",
        "",
    ]


def render_markdown(doc: dict | None = None) -> str:
    """The full ``docs/CONTRACT.md`` text for the schema document `doc` (default: :func:`build_schema`)."""
    doc = build_schema() if doc is None else doc
    lines: list[str] = []
    lines += _header(doc)
    lines += _versioning()
    lines += _exit_codes(doc)
    lines += _errors(doc)
    lines += _limits(doc)
    lines += _formats(doc)
    lines += _project(doc)
    lines += _python_api()
    lines += _http(doc)
    lines += _mcp(doc)
    lines += _cli(doc)
    lines += _goldens()
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mode8.contract", description=__doc__.splitlines()[0])
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--write", metavar="PATH", help="Write the Markdown to PATH")
    group.add_argument("--check", metavar="PATH", help="Exit 1 if PATH differs from the rendered Markdown")
    args = ap.parse_args(argv)
    text = render_markdown()
    if args.write:
        Path(args.write).write_text(text, encoding="utf-8")
        return 0
    if args.check:
        path = Path(args.check)
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
        if current != text:
            print(f"{path} is out of date; run: python -m mode8.contract --write {path}", file=sys.stderr)
            return 1
        return 0
    sys.stdout.write(text)
    return 0



__all__ = ["EXPORT_FILES", "main", "render_markdown"]


if __name__ == "__main__":
    sys.exit(main())
