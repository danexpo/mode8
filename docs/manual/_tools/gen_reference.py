#!/usr/bin/env python3
"""Generate the schema-derived pages of the Mode 8 manual (``docs/manual/reference/``).

Usage (from the repository root, with an interpreter that can import ``mode8``)::

    python docs/manual/_tools/gen_reference.py --write          # (re)write the generated pages
    python docs/manual/_tools/gen_reference.py --check          # exit 1 if any generated page is stale
    python docs/manual/_tools/gen_reference.py --print cli.md   # print one page on stdout
    python docs/manual/_tools/gen_reference.py --list           # list the generated pages

``--dir DIR`` writes / checks another directory instead of ``docs/manual/reference``. With no
action the script runs ``--check``.

Every table on these pages comes from ``mode8 schema`` (:func:`mode8.schema.build_schema`), from
``mode8.__all__`` via :mod:`inspect`, from the bundled palettes, from real (offline, deterministic)
runs of the exporters, and from the pinned report key sets in ``tests/golden/outputs_v1.json``. The
hand-written prose (intros, route descriptions, format notes) lives here, next to the renderer, so
the pages are reproducible and cannot drift from the product: ``tests/test_manual_reference.py``
fails when a generated page differs from this script's output. The generator is stdlib-only (plus
``mode8`` itself) and deterministic: no timestamps, no absolute paths, no Python-version-dependent
text (argparse wording, annotations).
"""
from __future__ import annotations

import argparse
import contextlib
import inspect
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:  # use the mode8 package of this checkout, not some other install
    sys.path.insert(0, str(REPO))

REFERENCE_DIR = REPO / "docs" / "manual" / "reference"
GOLDEN_OUTPUTS = REPO / "tests" / "golden" / "outputs_v1.json"
TOOL = "docs/manual/_tools/gen_reference.py"
REGEN = f"python {TOOL} --write"

# ------------------------------------------------------------------------------------------ helpers


def frontmatter(title: str, summary: str, order: int) -> list[str]:
    return ["---", f"title: {title}", f"summary: {summary}", f"order: {order}", "---", "", f"# {title}", ""]


def generated_note(source: str) -> list[str]:
    return ["> [!NOTE]",
            f"> This page is generated from {source} by `{TOOL}`. To change it, change Mode 8 (or the prose in "
            "the generator) and run the generator with `--write`; a test fails when this page is out of date.",
            ""]


_RISKY = re.compile(r"<[A-Za-z/!?]|\*|\\|(?:^|[^\w])_|_(?:[^\w]|$)")
_LEAD = re.compile(r"^[(\[{\"']*")
_TRAIL = re.compile(r"[)\]},;:.\"'!?]*$")


def prose(text: Any) -> str:
    """Free text (help strings, descriptions) as safe Markdown.

    Existing code spans are kept; any other word that Markdown or GitHub would misread (``<name>``
    tags, ``*`` globs, edge underscores, backslashes) becomes a code span; a lone ``|`` becomes ``/``
    and a lone ``->`` becomes an arrow, so table cells never need escaping.
    """
    if text is None:
        return ""
    out = []
    for i, seg in enumerate(re.split(r"(`[^`]*`)", str(text).replace("\n", " "))):
        if i % 2:
            out.append(seg)
            continue

        def fix(m: re.Match) -> str:
            tok = m.group(0)
            if tok == "|":
                return "/"
            if tok == "->":
                return "→"
            if not _RISKY.search(tok):
                return tok
            lead = _LEAD.match(tok).group(0)
            trail = _TRAIL.search(tok[len(lead):]).group(0)
            core = tok[len(lead):len(tok) - len(trail)]
            if not core:
                return f"`{tok}`"
            return f"{lead}`{core}`{trail}"

        out.append(re.sub(r"\S+", fix, seg))
    return "".join(out)


def code(value: Any) -> str:
    return f"`{value}`"


def codes(values) -> str:
    return ", ".join(f"`{v}`" for v in values)


def jcode(value: Any) -> str:
    """A JSON value as inline code (`true`, `null`, `"text"`, `[1, 2]`)."""
    return f"`{json.dumps(value)}`"


def cell(text: Any) -> str:
    return ("" if text is None else str(text)).replace("\n", " ").replace("|", "\\|")


def table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]
    return out + [""]


def json_block(doc: Any) -> list[str]:
    return ["```json", json.dumps(doc), "```", ""]


def slug(heading: str) -> str:
    """The anchor the manual builder / GitHub derive from a heading."""
    text = heading.strip().lower().replace("`", "")
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _extras_cell(items: list[str]) -> str:
    """``ERROR_EXTRAS`` entries (``"param (when known)"``, ``"<any keyword extras>"``) as Markdown."""
    out = []
    for x in items:
        if x.startswith("<") and x.endswith(">"):
            out.append(prose(x[1:-1]))
            continue
        m = re.match(r"^(\w+)(.*)$", x)
        out.append(code(m.group(1)) + prose(m.group(2)) if m else prose(x))
    return ", ".join(out)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


_GOLDEN: dict | None = None


def golden() -> dict:
    """The pinned report key sets (``tests/golden/outputs_v1.json``): ``{cli|mcp|studio: {label: keys}}``."""
    global _GOLDEN
    if _GOLDEN is None:
        _GOLDEN = json.loads(GOLDEN_OUTPUTS.read_text(encoding="utf-8")) if GOLDEN_OUTPUTS.is_file() else {}
    return _GOLDEN


def golden_keys(surface: str, label: str) -> list[str] | None:
    doc = golden().get(surface, {}).get(label)
    if not isinstance(doc, dict) or set(doc) == {"content_type"}:
        return None
    return sorted(doc)


_SCHEMA: dict | None = None


def schema() -> dict:
    global _SCHEMA
    if _SCHEMA is None:
        from mode8.schema import build_schema

        _SCHEMA = build_schema()
    return _SCHEMA


# Cross-links (final paths from the manual's content contract), relative to reference/.
LINK = {
    "install": "../start/install.md",
    "comfyui": "../start/ai-setup.md",
    "offline": "../start/quickstart.md",
    "templates": "../start/starters.md",
    "projects": "../start/projects.md",
    "palettes": "../make/palettes.md",
    "art-types": "../make/sprites.md#art-types",
    "layers": "../agents/co-editing.md#layers",
    "humans-agents": "../agents/co-editing.md",
    "drafts": "../make/sprites.md#drafts",
    "studio": "../make/studio.md",
    "agents": "../agents/mcp.md",
    "generating": "../make/sprites.md",
    "animation": "../make/animation.md",
    "tiles": "../make/terrain.md",
    "swaps": "../make/palettes.md#palette-swaps",
    "vfx": "../make/effects.md",
    "lighting": "../ship/lighting.md",
    "ui": "../make/ui-and-fonts.md",
    "fonts": "../make/ui-and-fonts.md#fonts",
    "exporting": "../ship/exporting.md",
    "godot": "../ship/godot.md",
    "importing": "../make/importing.md",
    "aseprite": "../make/importing.md#aseprite",
    "quality": "../ship/checks.md",
}

# --------------------------------------------------------------------------------------------- CLI


def _command_exit_codes() -> dict[str, list[int]]:
    """Exit codes each top-level command can return, read from ``mode8.cli._dispatch``.

    Every command can exit 0 (success), 2 (usage / input error) and 3 (runtime error); a command whose
    dispatch branch (or its ``_cmd_*`` helper) returns ``CHECK_FAILED`` can also exit 1.
    """
    from mode8 import cli

    src = inspect.getsource(cli._dispatch)
    parts = re.split(r'\n    if args\.cmd == "([\w-]+)":', src)
    blocks: dict[str, str] = {}
    for name, body in zip(parts[1::2], parts[2::2]):
        blocks[name] = blocks.get(name, "") + body
    out: dict[str, list[int]] = {}
    for name, body in blocks.items():
        for helper in re.findall(r"\b(_cmd_\w+)\(", body):
            body += inspect.getsource(getattr(cli, helper))
        out[name] = [0, 1, 2, 3] if "CHECK_FAILED" in body else [0, 2, 3]
    commands = schema()["cli"]["commands"]
    missing = sorted(set(commands) - set(out))
    if missing:
        raise SystemExit(f"{TOOL}: cannot find the dispatch branch of: {', '.join(missing)}")
    return out


SERVER_COMMANDS = {
    "mcp": "Speaks MCP over stdin / stdout instead of printing a JSON report, and exits `0` when the client "
           "closes stdin. Without the optional SDK it prints the error envelope with the install hint and exits "
           "`3`.",
    "studio": "Needs the `studio` extra (without it: the error envelope with the install hint, exit `3`). "
              "Prints one ready document (`{\"ok\": true, \"url\", \"token\", ...}`) once the port is bound, "
              "then serves until interrupted (exit 0). A busy port is the error envelope with exit 3; a "
              "`--port` outside 1..65535 is an `InputError` (exit 2).",
}


def _cli_type(a: dict) -> str:
    if a["action"] in ("store_true", "store_false", "store_const"):
        return "flag"
    t = code(a["type"])
    nargs = a.get("nargs")
    if nargs == "+":
        return f"{t}, one or more"
    if nargs == "*":
        return f"{t}, zero or more"
    return t


def _cli_default(a: dict) -> str:
    if a["action"] in ("store_true", "store_false", "store_const"):
        return ""
    d = a["default"]
    if d is None:
        return ""
    if isinstance(d, list):
        return code(",".join(str(v) for v in d))
    return code(d)


def _cli_desc(a: dict) -> str:
    bits = []
    if a["required"] and a["kind"] == "option":
        bits.append("**Required.**")
    if a.get("help"):
        h = prose(a["help"]).strip()
        bits.append(h if h.endswith(".") else h + ".")
    if a["choices"]:
        bits.append("One of " + codes(a["choices"]) + ".")
    return " ".join(bits)


def _arg_label(a: dict) -> str:
    if a["kind"] == "positional":
        return code(a["name"])
    return ", ".join(code(f) for f in a["flags"])


def _synopsis(path: str, cmd: dict) -> str:
    parts = ["mode8", path]
    has_optional = False
    for a in cmd["arguments"]:
        if a["kind"] == "positional":
            name = a.get("metavar") or a["name"]
            if a.get("nargs") == "+":
                parts.append(f"{name}...")
            elif a.get("nargs") in ("?", "*"):
                parts.append(f"[{name}{'...' if a.get('nargs') == '*' else ''}]")
            else:
                parts.append(name)
        elif a["required"]:
            parts.append(f"{a['name']} {a.get('metavar') or a['dest'].upper()}")
        else:
            has_optional = True
    if has_optional:
        parts.append("[options]")
    return " ".join(parts)


def _cli_command(out: list[str], path: str, cmd: dict, exit_codes: list[int] | None, level: str) -> None:
    out += [f"{level} `mode8 {path}`", ""]
    if cmd.get("help"):
        h = prose(cmd["help"]).strip()
        out += [h if h.endswith(".") else h + ".", ""]
    subs = cmd.get("subcommands", {})
    if subs:
        out += ["Subcommands: " + ", ".join(f"[`{n}`](#{slug(f'mode8 {path} {n}')})" for n in subs) + ".", ""]
    else:
        out += ["```text", _synopsis(path, cmd), "```", ""]
    if cmd["arguments"]:
        rows = [[_arg_label(a), _cli_type(a), _cli_default(a), _cli_desc(a)] for a in cmd["arguments"]]
        out += table(["Argument", "Type", "Default", "Description"], rows)
    for group in cmd.get("mutually_exclusive", []):
        out += ["Mutually exclusive: " + " / ".join(code(g) for g in group) + ".", ""]
    top = path.split()[0]
    if top in SERVER_COMMANDS:
        out += [SERVER_COMMANDS[top], ""]
    elif exit_codes is not None:
        line = "**Exit codes:** " + ", ".join(code(c) for c in exit_codes)
        if 1 in exit_codes:
            line += " (`1` when the report's top-level `pass` is `false`)"
        out += [line + ".", ""]
    keys = golden_keys("cli", path)
    if keys:
        out += ["**Report keys:** " + codes(keys) + ".", ""]
    for name, sub in subs.items():
        _cli_command(out, f"{path} {name}", sub, exit_codes, "####")


def render_cli() -> str:
    doc = schema()
    cli = doc["cli"]
    codes_by_cmd = _command_exit_codes()
    out = frontmatter("CLI Reference",
                      "Every mode8 subcommand and flag, with types, defaults, choices, exit codes and report keys.",
                      10)
    out += [
        f"This is the complete map of the `mode8` command line: all **{cli['command_count']} subcommands**, every "
        "flag they accept, and what each one prints and exits with. It is the human-readable twin of "
        "`mode8 schema --section cli`, so if a flag is not on this page, it does not exist in Mode 8 "
        f"{doc['mode8_version']}.",
        "",
    ] + generated_note("`mode8 schema --section cli`, `mode8.cli` and `tests/golden/outputs_v1.json`") + [
        "## How every command behaves",
        "",
        "- " + prose(cli["output"]["stdout"]),
        "- Success prints `{\"ok\": true, ...}` plus the command's report keys. Check commands also report a "
        "top-level `pass`.",
        "- Failure prints `{\"ok\": false, \"error\": {\"type\", \"msg\", ...}}`. The shapes, error types and "
        f"exit codes are on [Output Envelope and Exit Codes](output-envelope.md).",
        "- `mode8 --version` and `-h` / `--help` (on every command) print plain text, not JSON.",
        "- Paths are ordinary filesystem paths, relative to your current directory.",
        "",
        "Here is the quickest way to see a report:",
        "",
        "```bash",
        "mode8 draft knight_right --out knight.png",
        "```",
        "",
        "Global flags: " + codes(a["name"] for a in cli["global_flags"]) + ".",
        "",
        "## Reading the tables",
        "",
        "- **Type** is the value's parser: `str`, `int`, `float`, `positive_int` (an integer of at least 1), "
        "`size` (`WxH`, e.g. `64x72`), `margins` (9-slice margins). A **flag** takes no value.",
        "- **Default** is what you get when you leave the argument out. An empty cell means \"not set\": "
        "the command then picks its own behaviour, described in the text.",
        "- **Exit codes** lists what the command can return. `0` success, `1` a check failed, `2` bad input, "
        "`3` runtime error.",
        "- **Report keys** are the top-level keys of the JSON report in a representative run, as pinned by the "
        "contract tests. Some keys only appear with certain flags. New keys may be added in minor releases, "
        "so ignore keys you do not know.",
        "",
        "## Commands at a glance",
        "",
    ]
    rows = []
    for name, cmd in cli["commands"].items():
        rows.append([f"[`mode8 {name}`](#{slug('mode8 ' + name)})", prose(cmd.get("help") or ""),
                     ", ".join(code(c) for c in codes_by_cmd[name]) if name not in SERVER_COMMANDS else "server"])
    out += table(["Command", "What it does", "Exit codes"], rows)
    out += ["## Commands", ""]
    for name, cmd in cli["commands"].items():
        _cli_command(out, name, cmd, codes_by_cmd.get(name), "###")
    out += [
        "## See also",
        "",
        "- [Output Envelope and Exit Codes](output-envelope.md) for the JSON shapes and error types.",
        "- [MCP Tools](mcp-tools.md) for the same operations as agent tools.",
        "- [Limits](limits.md) for the caps on sizes, frames and counts.",
        f"- [Quickstart (offline)]({LINK['offline']}) to try the CPU-only commands end to end.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# --------------------------------------------------------------------------------------------- MCP


def _jtype(s: dict) -> str:
    if "anyOf" in s:
        return " or ".join(dict.fromkeys(_jtype(x) for x in s["anyOf"]))
    t = s.get("type")
    if isinstance(t, list):
        return " or ".join(_jtype({**s, "type": x}) for x in t)
    if t == "array":
        item = s.get("items")
        return f"array of {_jtype(item)}" if isinstance(item, dict) and item else "array"
    return code(t or "any")


def _constraints(s: dict) -> str:
    bits = []
    for src in [s, *s.get("anyOf", [])]:
        if "enum" in src:
            vals = [v for v in src["enum"] if v is not None]
            bits.append("One of " + codes(vals) + ".")
        items = src.get("items")
        if isinstance(items, dict) and "enum" in items:
            bits.append("Items one of " + codes(items["enum"]) + ".")
        rng = []
        for key, label in (("minimum", ">="), ("exclusiveMinimum", ">"), ("maximum", "<=")):
            if key in src:
                rng.append(f"{label} {src[key]}")
        if rng:
            bits.append("Range: " + ", ".join(rng) + ".")
        if src.get("type") == "array" and "minItems" in src:
            lo, hi = src["minItems"], src.get("maxItems")
            bits.append(f"Exactly {lo} items." if lo == hi else
                        (f"{lo} to {hi} items." if hi is not None else f"At least {lo} item{'s' if lo != 1 else ''}."))
    return " ".join(dict.fromkeys(bits))


def _sentence(text: str) -> str:
    text = text.strip()
    return text if not text or text.endswith((".", ")")) else text + "."


def render_mcp() -> str:
    doc = schema()
    mcp = doc["mcp"]
    if not mcp.get("available"):
        raise SystemExit(f"{TOOL}: the MCP tool specs are unavailable: {mcp.get('failure')}")
    res = mcp["result"]
    out = frontmatter("MCP Tools",
                      "Every tool the Mode 8 MCP server offers, with parameter types, defaults, ranges and "
                      "result keys.",
                      20)
    out += [
        f"`{mcp['command']}` turns Mode 8 into an MCP server, so an agent can draft, animate, lint, export and "
        f"co-edit project assets through **{mcp['tool_count']} tools**. This page lists every tool and every "
        "parameter exactly as the server validates them. Wiring the server into a client is covered in "
        f"[Agents and MCP]({LINK['agents']}).",
        "",
    ] + generated_note("`mode8 schema --section mcp` and `tests/golden/outputs_v1.json`") + [
        "## The server",
        "",
        f"- Command: `{mcp['command']}` (transport: {mcp['transport']}, server name `{mcp['server']}`).",
        f"- Install the optional SDK first: `{mcp['install']}`.",
        "- Every tool's input schema refuses unknown arguments (`additionalProperties: false`).",
        "- Paths are local filesystem paths, resolved by the server process.",
        "",
        "## Results",
        "",
        "A tool returns " + prose(res["content"]) + ". The JSON block is the envelope you know from the CLI, "
        "plus the tool name:",
        "",
    ] + json_block(res["ok"]) + [
        "A failed call:",
        "",
    ] + json_block(res["error"]) + [
        "- " + _sentence(prose(res["input_error"][0].upper() + res["input_error"][1:])),
        "- An unknown tool name reports `UnknownToolError`.",
        "- The other error types and their extras are on [Output Envelope and Exit Codes](output-envelope.md).",
        "",
        "## Resources",
        "",
    ]
    out += table(["URI", "Name", "Content"],
                 [[code(uri), code(r["name"]), prose(r["description"])] for uri, r in sorted(mcp["resources"].items())])
    tools = mcp["tools"]
    groups = [("Pixel tools", "Stateless tools that read and write image files.",
               [n for n in tools if not n.startswith("mode8_project_")]),
              ("Project tools", "Tools that open a Mode 8 project (a directory with `mode8.toml`) and edit its assets "
               "as journaled, undoable `agent` operations. See "
               f"[Humans and Agents]({LINK['humans-agents']}) for how they co-exist with Studio edits.",
               [n for n in tools if n.startswith("mode8_project_")])]
    out += ["## Tools at a glance", ""]
    rows = []
    for _title, _intro, names in groups:
        for n in names:
            first = re.split(r"(?<=[.])\s", tools[n]["description"], maxsplit=1)[0]
            rows.append([code(n), prose(first)])
    out += table(["Tool", "What it does"], rows)
    for title, intro, names in groups:
        out += [f"## {title}", "", intro, ""]
        for name in names:
            tool = tools[name]
            s = tool["input_schema"]
            required = set(s.get("required", []))
            out += [f"### `{name}`", "", prose(tool["description"]), ""]
            rows = []
            for pname, ps in s.get("properties", {}).items():
                desc = " ".join(x for x in (_sentence(prose(ps.get("description", ""))), _constraints(ps)) if x)
                rows.append([code(pname), _jtype(ps), "yes" if pname in required else "",
                             jcode(ps["default"]) if "default" in ps else "", desc])
            if rows:
                out += table(["Parameter", "Type", "Required", "Default", "Description"], rows)
            else:
                out += ["This tool takes no parameters.", ""]
            keys = golden_keys("mcp", name)
            if keys:
                out += ["**Result keys:** " + codes(keys) + ".", ""]
    out += [
        "## See also",
        "",
        f"- [Agents and MCP]({LINK['agents']}) to connect the server to Claude Code or another client.",
        "- [CLI Reference](cli.md): every tool has a matching CLI command with the same names in kebab-case.",
        "- [Output Envelope and Exit Codes](output-envelope.md) for error types and extras.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------------------------------- Studio HTTP

# What each Studio route does (hand-written; every route in the schema must have an entry).
ROUTE_GROUPS: list[tuple[str, str, list[str]]] = [
    ("Pages and info", "The Studio page, license information and project-wide facts.",
     ["GET /", "GET /static/{path}", "GET /source", "GET /api/info", "GET /api/doctor", "POST /api/project/starter"]),
    ("Palettes", "Bundled palettes plus the project's own `palettes/<name>.gpl` files.",
     ["GET /api/palettes", "POST /api/palettes/import", "PUT /api/palettes/{name}", "DELETE /api/palettes/{name}"]),
    ("Assets", "Create, read and edit the assets under `assets/<name>/`.",
     ["GET /api/assets", "POST /api/assets", "POST /api/assets/import", "GET /api/assets/{name}", "GET /api/assets/{name}/image/{kind}",
      "GET /api/assets/{name}/pixels/{kind}", "PUT /api/assets/{name}/pixels/{kind}",
      "POST /api/assets/{name}/draft", "POST /api/assets/{name}/parts", "POST /api/assets/{name}/rig",
      "POST /api/assets/{name}/outline", "POST /api/assets/{name}/palette-swap",
      "POST /api/assets/{name}/wrap-shift", "GET /api/assets/{name}/lint", "POST /api/assets/{name}/lint",
      "POST /api/assets/{name}/lint-fix"]),
    ("Asset management", "Rename, duplicate, delete and restore assets, resize the canvas and edit the frame list. "
     "Every change is one journaled, undoable operation.",
     ["POST /api/assets/{name}/rename", "POST /api/assets/{name}/duplicate", "DELETE /api/assets/{name}",
      "POST /api/assets/restore", "POST /api/assets/{name}/resize", "POST /api/assets/{name}/frames"]),
    ("Gameplay boxes", "Hurt, hit and body boxes per frame, as the Godot scene export uses them.",
     ["GET /api/assets/{name}/boxes", "PUT /api/assets/{name}/boxes"]),
    ("History", "Undo, redo and the operation journal (shared with the CLI and agents).",
     ["GET /api/assets/{name}/history", "POST /api/assets/{name}/undo", "POST /api/assets/{name}/redo"]),
    ("Layers", "The asset's layer stack. Every edit is one journaled, undoable operation.",
     ["GET /api/assets/{name}/layers", "POST /api/assets/{name}/layers", "POST /api/assets/{name}/layers/reorder",
      "POST /api/assets/{name}/layers/flatten", "PATCH /api/assets/{name}/layers/{layer_id}",
      "DELETE /api/assets/{name}/layers/{layer_id}", "POST /api/assets/{name}/layers/{layer_id}/duplicate",
      "POST /api/assets/{name}/layers/{layer_id}/merge-down"]),
    ("Export", "Export an asset and download the files.",
     ["POST /api/assets/{name}/export", "GET /api/exports/{name}", "GET /api/exports/{name}/{filename}",
      "GET /api/exports/{name}.zip", "POST /api/exports/{name}/open"]),
    ("Generation jobs", "Background ComfyUI jobs. These need a reachable ComfyUI backend.",
     ["GET /api/jobs", "POST /api/jobs/gen", "POST /api/jobs/inpaint", "POST /api/jobs/animate", "GET /api/jobs/{job_id}",
      "GET /api/jobs/{job_id}/candidate/{index:int}", "POST /api/jobs/{job_id}/accept",
      "POST /api/jobs/{job_id}/cancel", "POST /api/jobs/{job_id}/retry"]),
    ("Live updates", "A WebSocket for file, palette and job events.", ["WEBSOCKET /ws"]),
]

ROUTE_DOCS: dict[str, str] = {
    "GET /": "Serves the Studio page. Opening it with `?token=<token>` stores the session token in an HTTP-only "
             "cookie, so the page's own API calls are authorized.",
    "GET /static/{path}": "Static files of the Studio page (scripts, styles).",
    "GET /source": "License and source location: `{\"ok\": true, \"license\", \"mode8_version\", \"source_url\"}`. A "
                   "browser (an `Accept: text/html` request) is redirected to the source URL instead.",
    "GET /api/info": "Project config, Mode 8 version and every catalog the UI needs: archetypes, rigs, tile kinds, "
                     "export and engine formats, metrics, dithers, art types and UI-kit kinds, styles and states.",
    "GET /api/doctor": "The `mode8 doctor` readiness report for the configured ComfyUI. Optional query `preset`.",
    "POST /api/project/starter": "Scaffolds one of the built-in starter packs (`platformer`, `topdown`, `isometric`, "
                                 "`scifi`) into the open project (optional `force: true` to reset existing assets).",
    "GET /api/palettes": "Every palette Studio can use (bundled and project), with colors as hex.",
    "POST /api/palettes/import": "Imports GIMP `.gpl` or hex palette `text` as the project palette `name` (201). "
                                 "`#000000` entries are dropped and reported in `dropped_black`.",
    "PUT /api/palettes/{name}": "Creates or replaces the project palette `palettes/<name>.gpl` from `colors` (a list "
                                "of `#rrggbb` strings or `[r, g, b]` triples). Bundled palettes are never touched.",
    "DELETE /api/palettes/{name}": "Deletes a project palette. A palette still used by an asset or as the project "
                                   "`default_palette` is a 409 `PaletteInUseError` listing `used_by`, unless the body "
                                   "says `{\"force\": true}`. Bundled palettes cannot be deleted.",
    "GET /api/assets": "A summary row for every asset in the project.",
    "POST /api/assets": "Creates an asset (201): blank, from a draft `archetype`, an `art_type` profile, or a UI-kit "
                        "piece (`ui_kind`, `style`, `state`). A name that is already taken is a 409 "
                        "`AssetExistsError`.",
    "POST /api/assets/import": "Imports a base64-encoded `.png` or `.aseprite` upload (`data_b64`, optional `filename`, "
                               "`name`, `palette`, `layers`) as a new project asset (201).",
    "GET /api/assets/{name}": "Everything about one asset: sidecar, `master_sha256` (send it back as "
                              "`expected_sha256`), frames, overrides, layers, lint, undo flags and image URLs.",
    "GET /api/assets/{name}/image/{kind}": "PNG bytes of one image of the asset. `kind` is `master`, `draft`, "
                                           "`parts`, `pins`, `frame:<frame>`, `override:<frame>`, `layer:<id>` or "
                                           "`parts_overlay` (a colored rendering of the part map).",
    "GET /api/assets/{name}/pixels/{kind}": "Raw pixels of one image as JSON (`width`, `height`, `rgba_b64`, "
                                            "`sha256`, `exists`) for the editor. `kind` as for the image route, "
                                            "except `parts_overlay`; `parts` also returns `parts_b64` and `legend`.",
    "PUT /api/assets/{name}/pixels/{kind}": "Writes edited pixels (journaled, default actor `human`). `kind` is "
                                            "`master`, `layer:<id>`, `draft`, `parts`, `pins` or `frame:<frame>` "
                                            "(saved as a sparse override against the rig frame). Pass "
                                            "`expected_sha256` for a conflict check. The accepted fields depend "
                                            "on the kind (table below).",
    "POST /api/assets/{name}/draft": "Rebuilds the asset's 1x pose draft from an `archetype`.",
    "POST /api/assets/{name}/parts": "Creates the indexed `parts.png` part map. `mode` is `default` (the "
                                     "`rig`'s standard parts, the default) or `propose` (proposed from the draft); "
                                     "a matching `rig.json` is written when needed.",
    "POST /api/assets/{name}/rig": "Renders the animation frames from the master with a built-in or custom rig "
                                   "(optionally driven by the part map), composing saved overrides in.",
    "POST /api/assets/{name}/outline": "Redraws the 1px black outer outline of the master (an existing outline is "
                                       "stripped first).",
    "POST /api/assets/{name}/palette-swap": "Remaps the master onto another palette (`metric`, `dither`).",
    "POST /api/assets/{name}/wrap-shift": "Shifts the master, every layer, `pins.png` and `parts.png` by `dx` / `dy` "
                                          "with wrap-around, in one journal entry (handy for seamless tiles).",
    "GET /api/assets/{name}/lint": "Lints the master. Read-only: a GET never applies a fix. Optional queries "
                                   "`quality` and `check_interior_black`.",
    "POST /api/assets/{name}/lint": "Lints the master with options; `fix: true` also applies the lint auto-fixes "
                                    "and saves the master (journaled).",
    "POST /api/assets/{name}/lint-fix": "Applies the lint auto-fixes to the master and reports the new lint result.",
    "POST /api/assets/{name}/rename": "Renames the asset to `new_name`, moving every file of it in one journal "
                                      "entry; the answer is the asset under its new name plus `renamed_from`. A "
                                      "taken name is a 409 `AssetExistsError`. Undo on the new name renames it back "
                                      "(the detail's `undo_restores_asset` says to which name).",
    "POST /api/assets/{name}/duplicate": "Copies the asset (201) to `new_name` (default `<name>_copy`, then "
                                         "`<name>_copy2` ...). Its first Undo would delete the copy, so it is guarded "
                                         "like a creation (`undo_deletes_asset`, `keep_asset`).",
    "DELETE /api/assets/{name}": "Deletes the asset (journaled, so undoable) and answers `deleted`, a `restore` "
                                 "token and the undo flags. `expected_sha256` guards against a stale master.",
    "POST /api/assets/restore": "Brings a deleted asset back from its delete `token`. A stale token (the name was "
                                "reused or the delete was already undone) is a 409.",
    "POST /api/assets/{name}/resize": "Resizes the canvas of the master, draft, parts, pins, layers, every frame and "
                                      "override and `boxes.json` together (one journal entry): `width`, `height` and "
                                      "an `anchor` (`nw n ne w c e sw s se`, default `c`) or an explicit `offset` "
                                      "`[dx, dy]`. The answer carries `resize {from, to, offset, files, "
                                      "cropped_pixels}`.",
    "POST /api/assets/{name}/frames": "One frame-list operation per call (one journal entry each), chosen by `op`: "
                                      "`add` (`animation`, `to`, `source` blank or master), `duplicate` (`frame`), "
                                      "`delete` (`frame`, optional `animation` / `index`), `move` (`animation`, "
                                      "`frame` or `index`, `to`), `duration` (`animation`, `frame` or `index`, "
                                      "`ticks` 1..64: how many ticks of the fps the frame is held) and `timing` "
                                      "(`animation`, `fps`, `loop`). Frames made here are custom frames that a "
                                      "re-rig keeps.",
    "GET /api/assets/{name}/boxes": "The effective gameplay boxes (hand-edited overrides over the computed ones): "
                                    "`frame_size`, `pivot`, `body`, per-frame `hurtbox` / `hitbox` with `auto` "
                                    "flags, `computed`, the stored `overrides` (`boxes.json`), `orphaned` edits of "
                                    "frames that no longer exist, `sha256` and `export_applies`.",
    "PUT /api/assets/{name}/boxes": "Patches `boxes.json` (journaled): `body` (one shape per sprite) and `frames` "
                                    "{frame: {hurtbox, hitbox}}, each a box `{x, y, w, h}`, `null` (no box) or "
                                    "`\"auto\"` (back to computed); `replace: true` swaps the whole document. "
                                    "`expected_sha256` is the sha of `boxes.json`. Exports apply the result.",
    "GET /api/assets/{name}/history": "Journal entries for the asset, oldest first. Query `limit` (default 20, "
                                      "1..500).",
    "POST /api/assets/{name}/undo": "Undoes the most recent operation on the asset, whoever made it. With "
                                    "`keep_asset: true` an undo that would delete the asset (its creation is next) "
                                    "is refused (400 `NothingToUndoError`, `guarded: true`).",
    "POST /api/assets/{name}/redo": "Redoes the most recently undone operation.",
    "GET /api/assets/{name}/layers": "The layer stack bottom to top (`layers` is `null` for a flat asset) plus "
                                     "`master_sha256`.",
    "POST /api/assets/{name}/layers": "Adds a layer (blank, or from `rgba_b64` pixels). A flat asset becomes a stack "
                                      "first. Place it with `position` (`top`, `bottom`, `above:<id>`, `below:<id>`) "
                                      "or `index`.",
    "POST /api/assets/{name}/layers/reorder": "Reorders the stack; `order` lists every layer id, bottom to top.",
    "POST /api/assets/{name}/layers/flatten": "Drops the layer stack and keeps the flattened master.",
    "PATCH /api/assets/{name}/layers/{layer_id}": "Renames a layer, shows or hides it, or changes its opacity.",
    "DELETE /api/assets/{name}/layers/{layer_id}": "Deletes a layer (never the last one).",
    "POST /api/assets/{name}/layers/{layer_id}/duplicate": "Copies a layer to just above itself.",
    "POST /api/assets/{name}/layers/{layer_id}/merge-down": "Merges a layer into the layer below it.",
    "POST /api/assets/{name}/export": "Exports the asset's rig frames (or its master when it has none) to "
                                      "`exports/<name>/`. `formats` names export formats plus `aseprite`, as a list "
                                      "or a comma-separated string like `--formats` (default: `atlas`, `godot`, "
                                      "`gif` and `aseprite`); an unknown one is a 400 with `error.param` "
                                      "`formats`. The report is the "
                                      "`export_sprites` report with project-relative `files`, role-keyed `paths` "
                                      "and download `urls`.",
    "GET /api/exports/{name}": "What is exported on disk now: `exists`, `out_dir`, `out_dir_abs`, `file_list` "
                               "[{name, path, bytes, url, kind}], `total_bytes`, `zip_url`, `open_url`, "
                               "`updated_at` (the export result card survives a reload).",
    "GET /api/exports/{name}/{filename}": "Downloads one exported file. `.lua`, `.css`, `.html`, `.meta`, `.hex`, "
                                          "`.fnt`, `.gd`, `.anim` and `.controller` files are served as attachments.",
    "GET /api/exports/{name}.zip": "Every exported file of the asset as one zip attachment (`<name>_export.zip`, "
                                   "files under `<name>/`); 404 when nothing was exported.",
    "POST /api/exports/{name}/open": "Shows the export folder in the desktop's file manager: `{opened, path, "
                                     "reason}`; `opened` is false with a plain `reason` when the request is not from "
                                     "this machine or no opener exists.",
    "GET /api/jobs": "Every generation job of this Studio session.",
    "POST /api/jobs/gen": "Starts a ComfyUI generation job for `asset` (202). Candidates render one at a time; "
                          "progress (`stage`, `stage_label`, `step` / `steps`, `elapsed_s`, `eta_s`) arrives as "
                          "WebSocket events at least once a second, and finished candidates stream in. "
                          "`passes` 1 or 2 (default: 2 for a draft-guided job) chooses the second clean-up pass; "
                          "a job's `advice` [{code, text, params}] says how to retry in plain words.",
    "POST /api/jobs/inpaint": "Starts a ComfyUI inpaint job (202). The mask is `mask_b64` (raw RGBA or L), "
                              "`mask_png_b64` or `mask_rect`.",
    "POST /api/jobs/animate": "Starts an AI animation job for `asset` and `animation` (202; the asset needs a "
                              "sidecar `archetype` and a `prompt`): each frame of the rig animation is repainted "
                              "from its posed blockout with the master as the reference. Progress names the frame "
                              "(`frame`, `frames_total`, `frames_done`); finished frames stream in `frames`; "
                              "accept writes them all as custom frames.",
    "GET /api/jobs/{job_id}": "One job: status, stage, progress, candidates, `warnings` and `failure` (`null`, "
                              "or `{type, msg, title, hint, code, retryable, recheck, log_path, start_command}`).",
    "GET /api/jobs/{job_id}/candidate/{index:int}": "PNG bytes of one candidate of a job.",
    "POST /api/jobs/{job_id}/accept": "Accepts candidate `index` as the asset's new master (journaled; "
                                      "`expected_sha256`, `respect_pins` and `on_layers` apply).",
    "POST /api/jobs/{job_id}/cancel": "Cancels a running job. The body must be empty (`{}`).",
    "POST /api/jobs/{job_id}/retry": "Starts a new job with the parameters of a finished, failed or cancelled job "
                                     "(202; `retry_of` names the old one). `seed`: omitted keeps the old seed, "
                                     "`null` picks a fresh one; `passes` (gen and animate jobs) overrides the "
                                     "pass count.",
    "WEBSOCKET /ws": "Live events. The server greets with `hello` and answers a `{\"type\": \"ping\"}` message with "
                     "`pong`; file, palette and job changes are pushed as they happen.",
}


def render_studio() -> str:
    doc = schema()
    http = doc["http"]
    body = http["request_body"]
    caps = body["max_bytes"]
    fields = body["fields"]
    image_routes = set(caps["image_route_list"])
    routes = [f"{r['method']} {r['path']}" for r in http["routes"]]
    grouped = [k for _t, _i, keys in ROUTE_GROUPS for k in keys]
    missing = sorted(set(routes) - set(ROUTE_DOCS))
    extra = sorted(set(ROUTE_DOCS) - set(routes))
    unplaced = sorted(set(routes) - set(grouped))
    if missing or extra or unplaced:
        raise SystemExit(f"{TOOL}: Studio route docs out of sync: undocumented {missing}, stale {extra}, "
                         f"ungrouped {unplaced}")
    auth = http["auth"]
    out = frontmatter("Studio HTTP API",
                      "Every Mode 8 Studio route, its body fields, status codes, auth and WebSocket events.", 30)
    out += [
        f"`{http['server']}` is the browser workbench, and everything its UI does goes through a small JSON "
        f"API on your machine: **{http['route_count']} routes**. You can script it too, for example to drive "
        "Studio from a test or a custom tool. Using the UI itself is covered in "
        f"[Studio]({LINK['studio']}).",
        "",
    ] + generated_note("`mode8 schema --section http` and `tests/golden/outputs_v1.json`") + [
        "## Connecting",
        "",
        f"Install the extra (`{http['install']}`) and start Studio. It listens on "
        f"`{http['default_host']}:{http['default_port']}` by default and prints one ready document with the URL "
        "and a fresh session token:",
        "",
        "```bash",
        "mode8 studio my-game --no-browser",
        "```",
        "",
        "- Every `/api/*` route and `/ws` need the token: send the header "
        f"`{auth['header']}: <token>`, the query `?{auth['query']}=<token>` or the cookie `{auth['cookie']}`.",
        "- " + _sentence(prose(auth["host_check"][0].upper() + auth["host_check"][1:])),
        "- Every JSON response carries `\"ok\": true`; errors use the envelope "
        "`{\"ok\": false, \"error\": {\"type\", \"msg\", ...}}`.",
        "",
        "Here is a call with `curl`, using the token from the ready document:",
        "",
        "```bash",
        f"curl -s -H \"{auth['header']}: $TOKEN\" http://{http['default_host']}:{http['default_port']}/api/assets",
        "```",
        "",
        "## Request bodies",
        "",
        "- Bodies are JSON objects sent as `Content-Type: application/json` (anything else is a 415). Every "
        "mutating route refuses unknown fields with a 400 `InputError` that lists them in `error.fields`.",
        f"- Body cap: {caps['default']} bytes ({caps['default'] / 1048576:g} MiB); "
        f"{caps['image_routes']} bytes ({caps['image_routes'] / 1048576:g} MiB) on the image routes "
        "(" + codes(caps["image_route_list"]) + "). A larger body is a 413.",
        "- Many writes take `expected_sha256`: the SHA-256 you last read. If the file changed since, the write "
        "is refused with a 409 `ConflictError` instead of overwriting someone else's work.",
        "- `actor` (`human`, `agent` or `cli`) is who the journal records for the edit. Studio's own UI sends "
        "`human`.",
        "",
        "## Status codes",
        "",
    ]
    out += table(["Status", "Meaning"], [[code(k), prose(v)] for k, v in sorted(http["errors"]["status"].items())])
    out += ["Studio-specific error types (the shared ones are on "
            "[Output Envelope and Exit Codes](output-envelope.md)):", ""]
    out += table(["Type", "Status and extras"],
                 [[code(k), prose(v)] for k, v in sorted(http["errors"]["studio_error_types"].items())])
    out += ["## Routes at a glance", ""]
    rows = []
    for title, _intro, keys in ROUTE_GROUPS:
        for key in keys:
            method, path = key.split(" ", 1)
            rows.append([code(method), code(path), title])
    out += table(["Method", "Path", "Group"], rows)
    out += ["## Routes", ""]
    for title, intro, keys in ROUTE_GROUPS:
        out += [f"### {title}", "", intro, ""]
        for key in keys:
            out += [f"#### `{key}`", "", ROUTE_DOCS[key], ""]
            if key in fields:
                f = fields[key]
                out += [("**Body fields:** " + codes(f) + ".") if f else "**Body:** an empty object.", ""]
            if key in image_routes:
                out += [f"**Body cap:** {caps['image_routes'] / 1048576:g} MiB (image route).", ""]
            keys_ = golden_keys("studio", key)
            if keys_:
                out += ["**Response keys:** " + codes(keys_) + ".", ""]
            if key == "PUT /api/assets/{name}/pixels/{kind}":
                out += ["Body fields per kind:", ""]
                out += table(["Kind", "Body fields"],
                             [[code(k.rsplit("/", 1)[1]), codes(v)] for k, v in sorted(body["pixel_fields"].items())])
            if key == "WEBSOCKET /ws":
                out += ["**Events:** " + codes(http["websocket_events"]) + ".", ""]
                ws = golden_keys("studio", "WEBSOCKET /ws hello")
                if ws:
                    out += ["The `hello` event carries " + codes(ws) + ".", ""]
    out += [
        "## See also",
        "",
        f"- [Studio]({LINK['studio']}) for the workbench UI.",
        f"- [Layers and History]({LINK['layers']}) for conflict detection, undo and the journal.",
        "- [Limits](limits.md) for image and body caps.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# -------------------------------------------------------------------------------------- Python API


def _signature(obj: Callable, skip_self: bool = True) -> str:
    params = []
    for prm in inspect.signature(obj).parameters.values():
        if skip_self and prm.name == "self":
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
        if kind is inspect.Parameter.VAR_POSITIONAL:
            star = True
        if kind is inspect.Parameter.KEYWORD_ONLY and not star:
            out.append("*")
            star = True
        out.append(text)
    return "(" + ", ".join(out) + ")"


def _rst_to_md(text: str) -> str:
    """A docstring paragraph (reST-ish) as Markdown prose."""
    text = " ".join(text.split())
    text = re.sub(r":(?:class|func|data|mod|meth|attr):`~?([^`]+)`", r"`\1`", text)
    text = text.replace("``", "`")
    return prose(text)


def _doc_summary(obj: Any) -> str:
    doc = inspect.getdoc(obj) or ""
    return _rst_to_md(doc.split("\n\n")[0]) if doc else ""


def _wrap_signature(name: str, sig: str, width: int = 88) -> list[str]:
    line = f"{name}{sig}"
    if len(line) <= width:
        return [line]
    inner = sig[1:-1]
    parts, depth, cur = [], 0, ""
    for ch in inner:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return [f"{name}("] + [f"    {p}," for p in parts] + [")"]


_EXC_EXAMPLE = [
    "import mode8",
    "",
    "try:",
    "    mode8.export_sprites([\"missing.png\"], \"out\", name=\"hero\")",
    "except mode8.InputError as exc:  # NotFoundError is an InputError too",
    "    print(type(exc).__name__, exc)",
]


def _run_python(lines: list[str]) -> str:
    """Run an example in a scratch directory and return what it printed."""
    buf = io.StringIO()
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            with contextlib.redirect_stdout(buf):
                exec(compile("\n".join(lines), "<example>", "exec"), {"__name__": "__example__"})
        finally:
            os.chdir(old)
    return buf.getvalue()


def render_python_api() -> str:
    import mode8
    from mode8 import errors as errmod
    from mode8.project import Mode8Project

    funcs, excs = [], []
    for name in mode8.__all__:
        if name == "__version__":
            continue
        obj = getattr(mode8, name)
        if inspect.isclass(obj) and issubclass(obj, BaseException):
            excs.append((name, obj))
        elif not inspect.isclass(obj):
            funcs.append((name, obj))
    out = frontmatter("Python API",
                      "The stable names in mode8.__all__ with their signatures, plus the exception classes and "
                      "Mode8Project.",
                      40)
    out += [
        "Everything the CLI does is also a plain Python call. The names on this page (`mode8.__all__`) are the "
        "stable v1 API: their names, keyword names and defaults only change in a major release. Anything not "
        "listed here (other modules, names starting with `_`) is internal.",
        "",
    ] + generated_note("`mode8.__all__` via `inspect`") + [
        "## Importing",
        "",
        "`import mode8` is light: each name loads its submodule (and NumPy / Pillow) the first time you use it, "
        "and none of them import the optional `mcp` / `starlette` / `uvicorn` extras.",
        "",
        "```python",
        "import mode8",
        "",
        "report = mode8.export_sprites([\"frames/hero_idle.png\", \"frames/hero_walk_0.png\"], \"out\", name=\"hero\")",
        "print(report[\"files\"])",
        "```",
        "",
        "Keyword names and defaults are part of the contract; positional order is only guaranteed up to the first "
        "optional parameter, so pass optional arguments by keyword. Functions that write files return a "
        "JSON-friendly report dict, like the reports the CLI prints but without the `ok` key, which only the CLI, "
        "MCP and Studio add. The in-memory helpers (`animate_image`, `generate_tile_image`, `lint_image`, "
        "`pixelize_image`, `check_quality`) work on Pillow images. Errors are raised as the exceptions below "
        "instead of being printed as an envelope.",
        "",
        f"`mode8.__version__` is the release version string (`{mode8.__version__}`).",
        "",
        "## Functions",
        "",
    ]
    out += table(["Function", "Module", "Summary"], [[code(n), code(o.__module__), _doc_summary(o)] for n, o in funcs])
    for name, obj in funcs:
        out += [f"### {name}", "", "```python"] + _wrap_signature(name, _signature(obj)) + ["```", ""]
        summary = _doc_summary(obj)
        if summary:
            out += [summary, ""]
        out += [f"Defined in `{obj.__module__}`.", ""]
    out += [
        "## Exceptions",
        "",
        "All of them are importable from `mode8` and `mode8.errors`. The CLI, MCP and Studio turn them into the "
        "error envelope (`error.type` is the class name), so catching them in Python is the same as branching on "
        "`error.type` elsewhere.",
        "",
    ]
    extras = errmod.ERROR_EXTRAS
    rows = []
    for name, cls in excs:
        rows.append([code(name), code(cls.__mro__[1].__name__), _doc_summary(cls),
                     _extras_cell(extras.get(name, []))])
    out += table(["Class", "Base", "Meaning", "Envelope extras"], rows)
    out += [
        "`AssetExistsError` is also a Python `FileExistsError`, so an older `except FileExistsError` still "
        "catches it. `InputError` and its subclasses keep their extras in `.extra` (a dict). `ConflictError` has "
        "`.path`, "
        "`.expected_sha256` and `.actual_sha256`; `LayeredAssetError` has `.asset` and `.layer_count`; "
        "`ProjectVersionError` has `.path`, `.project_version` and `.supported_version`.",
        "",
        "```python",
    ] + _EXC_EXAMPLE + [
        "```",
        "",
        "It prints:",
        "",
        "```text",
        _run_python(_EXC_EXAMPLE).rstrip("\n"),
        "```",
        "",
        "## Mode8Project",
        "",
        f"`Mode8Project{_signature(Mode8Project)}` opens a project directory (one with `mode8.toml`) and is what "
        "the CLI, MCP server and Studio use underneath. Every write is journaled and undoable, and most writes accept "
        "`expected_sha256` for conflict detection. See [Project Format](project-format.md) for the files it "
        "manages.",
        "",
    ]
    methods = [m for m, v in sorted(vars(Mode8Project).items()) if not m.startswith("_") and callable(v)]
    rows = [[f"`{m}{_signature(getattr(Mode8Project, m))}`", _doc_summary(getattr(Mode8Project, m))]
            for m in methods]
    out += table(["Method", "Summary"], rows)
    props = [m for m, v in sorted(vars(Mode8Project).items()) if isinstance(v, property)]
    if props:
        out += ["Read-only properties: " + codes(props) + ".", ""]
    out += [
        "## See also",
        "",
        "- [CLI Reference](cli.md): each function backs a CLI command with the same names in kebab-case.",
        "- [Output Envelope and Exit Codes](output-envelope.md) for how exceptions become errors.",
        "- [Stability and Versioning](stability-and-versioning.md) for what may change in a minor release.",
        "",
    ]
    text = "\n".join(out).rstrip() + "\n"
    if re.search(r" at 0x[0-9a-f]+", text):
        raise SystemExit(f"{TOOL}: a default value has a non-deterministic repr")
    return text


# -------------------------------------------------------------------------------- output envelope


def _run_cli(argv: list[str], cwd: Path) -> tuple[int, dict]:
    """Run ``mode8 <argv>`` in-process in `cwd`; return (exit code, parsed stdout)."""
    from mode8 import cli

    buf, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    os.chdir(cwd)
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            try:
                code_ = cli.main(argv)
            except SystemExit as exc:
                code_ = int(exc.code or 0)
    finally:
        os.chdir(old)
    return code_, json.loads(buf.getvalue())


def render_output_envelope() -> str:
    from mode8.contract import ERROR_TYPES
    from mode8.errors import MAX_ECHO_CHARS, MAX_ERROR_CHARS

    doc = schema()
    cli_out = doc["cli"]["output"]
    extras = cli_out["error_extra"]
    exit_codes = sorted(doc["exit_codes"].items(), key=lambda kv: kv[1]["code"])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ok_code, ok_doc = _run_cli(["draft", "knight_right", "--out", "knight.png"], root)
        nf_code, nf_doc = _run_cli(["lint", "missing.png"], root)
        in_code, in_doc = _run_cli(["draft", "knight_right", "--out", "big.png", "--size", "2000x2000"], root)
    out = frontmatter("Output Envelope and Exit Codes",
                      "The one JSON shape every Mode 8 surface returns, the error types and the process exit codes.",
                      50)
    out += [
        "Mode 8 answers in one shape everywhere: the CLI, the MCP server and the Studio HTTP API all return a "
        "JSON object with `\"ok\": true` or `\"ok\": false`. Scripts and agents branch on `ok`, then on "
        "`error.type`, and never have to parse human text. This page is the full contract for that shape.",
        "",
    ] + generated_note("`mode8 schema` and real CLI runs") + [
        "## Success",
        "",
        "A successful command prints `{\"ok\": true}` plus its report keys. A real run:",
        "",
        "```bash",
        "$ mode8 draft knight_right --out knight.png",
        json.dumps(ok_doc),
        "```",
        "",
        f"It exits `{ok_code}`. Commands that check something (lint, verify, doctor and friends) also report a "
        "top-level `pass`. `ok: true` with `pass: false` means \"the command worked, and the check failed\": "
        "that is exit code `1`, not an error.",
        "",
        "A failure *inside* a successful report (a doctor probe, a job, a generation candidate) is reported as "
        "`\"failure\": {\"type\", \"msg\"}` (or `null`), never as `error`. The `error` key only ever holds the "
        "envelope below.",
        "",
        "## Errors",
        "",
        "Every error on every surface looks like this:",
        "",
    ] + json_block(cli_out["error"]) + [
        "`type` is the error class name and `msg` is a human message. Some types add extra keys inside "
        "`error`. A missing input file:",
        "",
        "```bash",
        "$ mode8 lint missing.png",
        json.dumps(nf_doc),
        "```",
        "",
        f"That one exits `{nf_code}`. An out-of-range value names the offending parameter in `error.param`:",
        "",
        "```bash",
        "$ mode8 draft knight_right --out big.png --size 2000x2000",
        json.dumps(in_doc),
        "```",
        "",
        f"That one exits `{in_code}`.",
        "",
        f"- Messages and string extras are clipped to {MAX_ERROR_CHARS} characters, and a value echoed inside a "
        f"message to {MAX_ECHO_CHARS}, so an error never mirrors a huge input back.",
        "- MCP results also carry `\"tool\": \"<tool name>\"` next to `ok`.",
        "- A command-line usage error (unknown flag, invalid choice) is a `UsageError` with an extra `usage` "
        "line; the human message also goes to stderr.",
        "- Branch on `type` and the documented extras. The `msg` wording may change in any release.",
        "",
        "## Error types",
        "",
    ]
    rows = []
    for name, (cli_code, status, meaning) in ERROR_TYPES.items():
        extra = _extras_cell(extras.get(name, []))
        rows.append([code(name) if not name.startswith("<") else "any other exception class", cli_code, status,
                     prose(meaning), extra])
    out += table(["Type", "CLI exit", "Studio HTTP", "Meaning", "Extras"], rows)
    out += [
        "`NotFoundError`, `AssetExistsError`, `NothingToUndoError` and `NothingToRedoError` are subclasses of "
        "`InputError`, so code "
        "that handles `InputError` handles them too. Studio adds a few HTTP-only types (`AuthError`, "
        "`ForbiddenError`, `PayloadTooLargeError`, ...), listed on [Studio HTTP API](studio-http-api.md).",
        "",
        "## Exit codes",
        "",
        "The CLI's exit code tells you what kind of outcome you got before you read a byte of stdout. They are "
        "`mode8.exitcodes` (" + codes(name for name, _v in exit_codes) + "):",
        "",
    ]
    out += table(["Code", "Name", "Meaning"],
                 [[code(v["code"]), code(k), prose(v["description"])] for k, v in exit_codes])
    out += [
        "## Reacting to an outcome",
        "",
        "A small decision table for scripts and agents:",
        "",
    ]
    out += table(["You see", "Do this"], [
        ["exit `0`", "Carry on."],
        ["exit `1`, `\"pass\": false`", "Read the report (`errors`, `issues`, `failed_assets`, `hints`), fix the art "
         "or the environment, then run again. Retrying unchanged gives the same answer."],
        ["exit `2`", "Fix the input: `error.param`, `error.path`, `error.asset` or `error.layer_id` point at it. "
         "Retrying unchanged gives the same answer."],
        ["exit `2`, `AssetExistsError`", "The asset name is taken. Pick another name, or edit the existing asset "
         "instead of creating it again."],
        ["exit `3`, `ConflictError`", "Someone else changed the file. Re-read it, redo your edit on the new "
         "pixels, and write again with the new `expected_sha256`."],
        ["exit `3`, `ProjectVersionError`", "The project was written by a newer Mode 8. Upgrade Mode 8; do not "
         "edit the `version` in `mode8.toml`."],
        ["exit `3`, other types", "A runtime or backend failure (ComfyUI down, disk full, ...). Read `msg`; retry "
         "only if the cause was transient."],
    ])
    out += [
        "In a shell script, the exit code is all you need for a first decision:",
        "",
        "```bash",
        "if mode8 lint hero.png --palette nes_crimson_hero > lint.json; then",
        "  echo \"clean\"",
        "else",
        "  echo \"lint exited $?\"",
        "fi",
        "```",
        "",
        "## See also",
        "",
        "- [Troubleshooting](troubleshooting.md) for real error messages and their fixes.",
        "- [CLI Reference](cli.md) for the exit codes of each command.",
        f"- [Agents and MCP]({LINK['agents']}) for how agents should react to each outcome.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------------------------------------- limits

LIMIT_PARAMS: dict[str, str] = {
    "max_atlas_side": "packed export atlas, imported sheet",
    "max_body_bytes": "Studio request bodies",
    "max_candidates": "`--n`, MCP / Studio `n`",
    "max_canvas_side": "`--size`, `--default-size`, Studio `size`",
    "max_fps": "`--fps`, MCP / Studio `fps`",
    "max_frames": "export and import inputs",
    "max_fx_frames": "`fx --frame-count`",
    "max_fx_side": "`fx --size`, `fx --source`",
    "max_gif_side": "`--gif-scale` x frame side",
    "max_image_body_bytes": "Studio pixel, layer and inpaint bodies",
    "max_image_side": "Studio `width` / `height`",
    "max_import_cells": "`import --cols` x `--rows`",
    "max_layers": "layer stacks",
    "max_padding": "`export --padding`",
    "max_extrude": "`export --extrude`",
    "max_palette_import_bytes": "Studio `POST /api/palettes/import` `text`",
    "max_render_res": "`gen --res`",
    "max_scale": "`--gif-scale`, `font --scale`",
}


def _limit_value(name: str, value: int) -> str:
    if name.endswith("_bytes"):
        mib = value / 1048576
        return f"{value} bytes ({mib:g} MiB)" if mib >= 1 else f"{value} bytes ({value / 1024:g} KiB)"
    if name.endswith(("_side", "_res")):
        return f"{value} px"
    return str(value)


def render_limits() -> str:
    lim = schema()["limits"]
    values = lim["values"]
    stale = sorted(set(values) ^ set(LIMIT_PARAMS))
    if stale:
        raise SystemExit(f"{TOOL}: LIMIT_PARAMS out of sync with mode8.limits: {stale}")
    with tempfile.TemporaryDirectory() as tmp:
        code_, err = _run_cli(["draft", "knight_right", "--out", "big.png", "--size", "2000x2000"], Path(tmp))
    out = frontmatter("Limits", "Every documented cap on sizes, frames, counts and request bodies.", 60)
    out += [
        "Mode 8 refuses absurd inputs up front instead of running out of memory halfway through a job. Every cap "
        "below is part of the v1 contract and lives in `mode8.limits`.",
        "",
    ] + generated_note("`mode8 schema --section limits`") + [
        "## What happens at a limit",
        "",
        "- " + prose(lim["error"]),
        "- " + prose(lim["policy"]),
        "",
        "For example:",
        "",
        "```bash",
        "$ mode8 draft knight_right --out big.png --size 2000x2000",
        json.dumps(err),
        "```",
        "",
        f"That exits `{code_}`. Pick a smaller value; retrying unchanged gives the same answer.",
        "",
        "## All limits",
        "",
    ]
    out += table(["Limit", "Value", "Applies to", "Where you meet it"],
                 [[code(k), _limit_value(k, v["value"]), prose(v["applies_to"]), LIMIT_PARAMS[k]]
                  for k, v in values.items()])
    out += [
        "Read the same numbers from a script:",
        "",
        "```bash",
        "mode8 schema --section limits",
        "```",
        "",
        "or in Python:",
        "",
        "```python",
        "from mode8 import limits",
        "",
        "print(limits.MAX_CANVAS_SIDE)",
        "```",
        "",
        "## See also",
        "",
        "- [Output Envelope and Exit Codes](output-envelope.md) for the `InputError` shape.",
        "- [Stability and Versioning](stability-and-versioning.md): limits can only go up in a minor release.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# -------------------------------------------------------------------------------- project format


def _project_examples() -> tuple[str, str, str]:
    """Real `mode8.toml`, `.mode8/.gitignore` and `layers/layers.json` from a scratch project."""
    from PIL import Image

    from mode8.project import Mode8Project, init_project

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "my-game"
        init_project(root)
        toml = (root / "mode8.toml").read_text(encoding="utf-8")
        gitignore = (root / ".mode8" / ".gitignore").read_text(encoding="utf-8")
        proj = Mode8Project(root)
        im = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        for x in range(2, 6):
            for y in range(2, 6):
                im.putpixel((x, y), (0xd0, 0x30, 0x30, 255))
        proj.create_asset("hero", master=im)
        proj.add_layer("hero", layer_name="Shading")
        layers = (root / "assets" / "hero" / "layers" / "layers.json").read_text(encoding="utf-8")
    return toml, gitignore, layers


def render_project_format() -> str:
    p = schema()["project"]
    sc = p["sidecar"]
    toml, gitignore, layers = _project_examples()
    out = frontmatter("Project Format",
                      "The on-disk layout of a Mode 8 project, mode8.toml keys, asset files, sidecar keys, layers "
                      "and journal.",
                      70)
    out += [
        "A Mode 8 project is a plain directory you can commit to git: a config file, one folder per asset, and a "
        "hidden journal that makes every edit undoable for humans and agents alike. This page is the exact "
        f"format; the ideas behind it are in [Projects]({LINK['projects']}).",
        "",
    ] + generated_note("`mode8 schema --section project` and a scratch project") + [
        "## Layout",
        "",
        "```text",
        "my-game/",
        f"  {p['config_file']}              project config",
        "  palettes/               project palettes (<name>.gpl)",
        "  assets/<name>/          one directory per asset",
        "  exports/<name>/         Studio exports (created on first export)",
        f"  {p['meta_dir']}/                 journal, snapshots, local-only candidates",
        "```",
        "",
        "Create one with `mode8 init`:",
        "",
        "```bash",
        "mode8 init my-game",
        "```",
        "",
        f"## {p['config_file']}",
        "",
        f"Project format version: **{p['format_version']}**. A fresh `mode8 init my-game` writes:",
        "",
        "```toml",
        toml.rstrip("\n"),
        "```",
        "",
    ]
    out += table(["Key", "Meaning"], [[code(k), prose(v)] for k, v in p["config_keys"].items()])
    out += [
        "> [!IMPORTANT]",
        "> " + prose(p["version_policy"]) + " Never raise or lower `version` by hand to get past this error: "
        "upgrade Mode 8 instead.",
        "",
        "## Asset files",
        "",
        f"Each asset lives in `{p['asset_dir']}`:",
        "",
    ]
    out += table(["File", "Meaning"], [[code(k), prose(v)] for k, v in p["asset_files"].items()])
    out += [
        "## The sidecar",
        "",
        f"`{sc['file']}` records where the master came from. Its `schema` key is `{sc['schema']}`. Keys are "
        "*core* (always written), *optional* (written when they apply) or *bookkeeping* (maintained by Mode 8):",
        "",
    ]
    out += table(["Key", "Kind", "Meaning"],
                 [[code(k), v["kind"], prose(v["description"])] for k, v in sc["keys"].items()])
    out += ["The `frames` record has the keys " + codes(sc["frames_keys"]) + ".", ""]
    out += [
        "## Layer stack",
        "",
        f"A layered asset keeps `{p['layers']['file']}` (format version {p['layers']['format_version']}, at most "
        f"{p['layers']['max_layers']} layers) plus one PNG per layer next to it. Layers are listed bottom to top. "
        "After `create_asset` and one `add_layer`, it looks like this:",
        "",
        "```json",
        layers.rstrip("\n"),
        "```",
        "",
        "`master.png` always equals the flattened visible layers, so tools that only understand flat sprites "
        f"keep working. Layers are covered in [Layers and History]({LINK['layers']}).",
        "",
        "## Journal and snapshots",
        "",
        f"- `{p['journal']}`: one JSON line per operation (who, what, which files, before and after SHA-256). "
        "Undo and redo work from it and the snapshots.",
        f"- `{p['snapshots']}`: content-addressed copies of every file version the journal refers to.",
        "- Actors recorded in the journal: " + codes(p["actors"]) + ".",
        f"- `{p['meta_dir']}/.gitignore` keeps local-only state out of git:",
        "",
        "```text",
        gitignore.rstrip("\n"),
        "```",
        "",
        "The easiest way to read the journal is a history report: `mode8_project_history` (MCP), "
        "`GET /api/assets/{name}/history` (Studio) or `Mode8Project.history_report` (Python). Write to a project "
        "only through Mode 8, so every change stays journaled and undoable.",
        "",
        "## See also",
        "",
        f"- [Projects]({LINK['projects']}) for how the pieces fit together.",
        f"- [Layers and History]({LINK['layers']}) for undo, redo and conflict detection.",
        "- [Python API](python-api.md) for `Mode8Project`.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# --------------------------------------------------------------------------------- engine formats

FORMAT_NOTES: dict[str, str] = {
    "atlas": "The shared packed sprite sheet: a PNG plus TexturePacker-style JSON-hash metadata (`frames`, "
             "`meta`), with Mode 8's `animations` and gameplay `boxes`. Most other formats reuse this atlas.",
    "godot": "A Godot 4 `SpriteFrames` resource whose `AtlasTexture` regions point into the atlas, one animation "
             f"per inferred (or `--animations`) animation. See [Godot]({LINK['godot']}).",
    "gif": "An animated, upscaled preview GIF (`--gif-scale`, `--fps`). For eyeballing, not for games.",
    "godot_scene": "A Godot 4 `.tscn` scene with the sprite, its feet pivot and per-frame hit / hurt boxes "
                   f"(refined by `--parts` / `--facing`). See [Godot]({LINK['godot']}).",
    "normal": "A palette-quantized normal-map atlas plus a `CanvasTexture` resource for Godot 2D lighting "
              f"(`--bevel`, `--strength`, `--levels`). See [Lighting Maps]({LINK['lighting']}).",
    "emission": "An emission atlas of the glowing pixels plus a Godot shader and material "
                f"(`--emissive` and friends). See [Lighting Maps]({LINK['lighting']}).",
    "pixi": "A PixiJS Spritesheet JSON (`frames`, `animations`, `meta`) for PixiJS v7 and v8. Every frame carries a "
            "normalized `anchor` from the feet pivot; per-animation `fps` / `loop` live under `meta.mode8`.",
    "phaser": "Phaser 3 files: a JSON-hash atlas with a per-frame feet `anchor` (load it with `this.load.atlas`) and "
              "Animation Manager JSON (load it with `this.load.animation`).",
    "love2d": "A self-contained Lua module that returns a table (`image`, `frames`, `animations`, `pivot`, ...), "
              "loadable with `love.filesystem.load(\"hero.lua\")()`.",
    "css": "A stylesheet with one class per frame (`background-position`) and one `@keyframes` animation per "
           "animation, plus a self-contained demo page.",
    "indexed": "A palette-indexed (mode `P`) PNG of the atlas, index 0 transparent, plus the palette as `.hex` lines. "
               "Pass `--palette` to fix the color table order.",
    "unity": "A Unity `TextureImporter` `.meta` that imports the atlas as a pixel-art sprite sheet in *Multiple* mode, "
             "one named sprite per frame (`--pixels-per-unit`, `--guid-namespace`).",
}


def _export_run() -> tuple[dict, dict[str, list[str]], dict[str, list[str]]]:
    """Export a tiny two-animation sprite in every format; return the report, the files per format and
    the top-level keys of every JSON file written."""
    from PIL import Image

    from mode8.export import EXPORT_FORMATS, export_sprites

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        frames = root / "frames"
        frames.mkdir()
        for i, fname in enumerate(("hero_idle", "hero_walk_0", "hero_walk_1")):
            im = Image.new("RGBA", (12, 16), (0, 0, 0, 0))
            for x in range(3, 9):
                for y in range(2 + (i % 2), 15):
                    im.putpixel((x, y), (0xd0, 0x30, 0x30, 255) if y < 12 else (0x30, 0x30, 0xd0, 255))
            im.putpixel((5, 4), (0xff, 0xe0, 0x40, 255))
            im.save(frames / f"{fname}.png")
        inputs = sorted(str(p) for p in frames.iterdir())
        palette = ["#000000", "#d03030", "#3030d0", "#ffe040"]
        files: dict[str, list[str]] = {}
        for fmt in EXPORT_FORMATS:
            out = root / "out" / fmt
            export_sprites(inputs, str(out), name="hero", formats=[fmt], palette=palette)
            files[fmt] = sorted(p.name for p in out.iterdir())
        full = root / "out" / "_all"
        rep = export_sprites(inputs, str(full), name="hero", formats=list(EXPORT_FORMATS), palette=palette)
        json_keys = {}
        for p in sorted(full.iterdir()):
            if p.suffix == ".json":
                data = json.loads(p.read_text(encoding="utf-8"))
                json_keys[p.name] = list(data) if isinstance(data, dict) else []
    return rep, files, json_keys


def render_engine_formats() -> str:
    from mode8.contract import EXPORT_FILES, OTHER_FILES

    f = schema()["formats"]
    rep, files, json_keys = _export_run()
    stale = sorted(set(f["export"]) ^ set(FORMAT_NOTES))
    if stale:
        raise SystemExit(f"{TOOL}: FORMAT_NOTES out of sync with the export formats: {stale}")
    out = frontmatter("Engine Formats",
                      "Every export format, the files it writes, their keys and how stable each one is.", 80)
    out += [
        "`mode8 export` packs your frames into one atlas and then writes it out for the engines you name with "
        "`--formats`. This page lists every format, the exact files it writes for `--name hero`, the keys in its "
        f"JSON files and its stability. The how-to lives in [Exporting to Game Engines]({LINK['exporting']}).",
        "",
    ] + generated_note("`mode8 schema --section formats` and a real export in every format") + [
        "## Choosing formats",
        "",
        "Pass a comma-separated list. The default is " + code(",".join(f["export_default"])) + ":",
        "",
        "```bash",
        "mode8 export frames/ --out-dir out --name hero --formats atlas,godot,pixi,phaser",
        "```",
        "",
        "Formats that need the atlas (most of them) write it too, so you never have to ask for `atlas` "
        "explicitly. `<name>` below is `--name` (default `sprite`).",
        "",
        "## All export formats",
        "",
    ]
    out += table(["Format", "Group", "Stability", "Files"],
                 [[code(k), v["group"], v["stability"], EXPORT_FILES[k]] for k, v in f["export"].items()])
    exp = [k for k, v in f["export"].items() if v["stability"] == "experimental"]
    if exp:
        out += ["> [!WARNING]",
                "> " + ", ".join(code(k) for k in exp) + (" is" if len(exp) == 1 else " are") + " **experimental**: "
                "file contents may change in any minor release. Everything else on this page is stable under the "
                "v1 contract.", ""]
    out += ["## Formats in detail", ""]
    for fmt, info in f["export"].items():
        out += [f"### {fmt}", "", FORMAT_NOTES[fmt], ""]
        out += [f"**Stability:** {info['stability']}. **Writes for `--name hero`:** " + codes(files[fmt]) + ".", ""]
        jsons = [n for n in files[fmt] if n in json_keys and n.startswith("hero") and
                 (fmt == "atlas" or n != "hero_atlas.json")]
        for n in jsons:
            out += [f"Top-level keys of `{n}`: " + codes(json_keys[n]) + ".", ""]
        section = rep.get(fmt)
        if isinstance(section, dict):
            out += ["Report section `" + fmt + "`: " + codes(section) + ".", ""]
    out += [
        "## Other generators",
        "",
        "Autotiles, UI kits and bitmap fonts have their own `--formats`:",
        "",
    ]
    rows = []
    for gen in ("autotile", "ui", "font"):
        rows.append([f"`mode8 {gen}`", ", ".join(f"`{k}` ({v})" for k, v in f[gen].items()), OTHER_FILES[gen]])
    out += table(["Command", "Formats (stability)", "Files"], rows)
    out += [
        "## Versioned manifests",
        "",
        "- `<name>_ui.json`, `<name>_font.json` and `<name>_autotile.json` carry `format_version` (their own "
        "format, an integer) and `mode8_version` (the app that wrote them). The autotile JSON also keeps its "
        "older `app` / `version` keys.",
        "- The atlas JSON keeps TexturePacker's `meta.app` / `meta.version`.",
        "- A project's `layers.json` carries `version`, and `mode8.toml` carries `version` "
        "(see [Project Format](project-format.md)).",
        "- A format version only increases in a major release, unless the change is additive.",
        "",
        "## Animation timing",
        "",
        "`mode8 anim` writes a timing sidecar next to its frames, `<prefix>.anim.json` (report key "
        "`timing_sidecar`). It records each animation's frames, `fps` and `loop`. `mode8 export` and "
        "`mode8 import` of those PNGs read it, so an animation keeps its own frame rate instead of falling back "
        "to `--fps`; `export --animations` accepts the file too:",
        "",
        "```bash",
        "mode8 anim hero.png --rig humanoid --out-dir frames --prefix hero",
        "mode8 export frames/ --out-dir out --name hero --formats atlas,godot",
        "```",
        "",
        "The export report names the sidecar it used in `timing_sidecar` (`null` when there was none). Every "
        "animation gets its own tag in the atlas JSON `meta.frameTags`, in every engine format.",
        "",
        "## Quality report",
        "",
        "`mode8 lint --quality` (MCP `mode8_lint` with `quality`, Python `check_quality`) adds an advisory "
        "quality report. Its rules are "
        + codes(f["quality"]["rules"]) + ". Its keys:",
        "",
    ]
    out += table(["Key", "Stability"], [[code(k), v] for k, v in f["quality"]["result_keys"].items()])
    q = f["quality"]["score"]
    out += [f"The `score` ranges {q['range'][0]}..{q['range'][1]} and is {q['stability']} ({prose(q['note'])}). "
            "Metric keys: " + codes(f["quality"]["metrics"]) + ". Each issue has " + codes(f["quality"]["issue_keys"])
            + ".", ""]
    out += [
        "## See also",
        "",
        f"- [Exporting to Game Engines]({LINK['exporting']}) for loading code per engine.",
        f"- [Godot]({LINK['godot']}) for scenes, hitboxes and `.res` atlases.",
        f"- [Quality Checks]({LINK['quality']}) for lint and the quality report.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------------------------- bundled palettes


def _palettes() -> list[dict]:
    from mode8.mcp_server import list_palettes

    out = []
    for pal in list_palettes():
        title, note, names = pal["name"], "", {}
        lines = Path(pal["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines:
            m = re.match(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s*(.*)$", line)
            if m:
                hexv = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in m.groups()[:3]))
                names.setdefault(hexv, m.group(4).strip())
            elif line.startswith("Name:"):
                title = line[5:].strip().removeprefix("Mode 8 - ")
            elif line.startswith("#") and not note:
                note = line[1:].strip()
        colors = pal["colors"]
        named = [names.get(c, "") for c in colors]
        if all(re.fullmatch(r"Color \d+", n or "Color 0") for n in named):
            named = None
        out.append({"name": pal["name"], "title": title, "note": note, "colors": colors, "names": named})
    return out


def render_bundled_palettes() -> str:
    pals = _palettes()
    with_black = [p["name"] for p in pals if "#000000" in p["colors"]]
    black = ("None of these palettes contains pure black (`#000000`), on purpose." if not with_black else
             "Only " + codes(with_black) + " contain pure black (`#000000`).")
    out = frontmatter("Bundled Palettes", "Every palette that ships with Mode 8, with each color's hex value.", 90)
    out += [
        f"Mode 8 ships **{len(pals)} palettes** that you can use anywhere a palette is accepted, by name: "
        "`--palette nes_crimson_hero`, `default_palette` in `mode8.toml`, MCP `palette`, Studio's palette picker. "
        f"Why palettes matter so much in Mode 8 is explained in [Palettes]({LINK['palettes']}).",
        "",
    ] + generated_note("the bundled `.gpl` files (the `mode8://palettes` resource)") + [
        "## Using a bundled palette",
        "",
        "```bash",
        "mode8 draft knight_right --palette nes_crimson_hero --out knight.png",
        "mode8 lint knight.png --palette nes_crimson_hero",
        "```",
        "",
        "> [!TIP]",
        "> " + black + " Mode 8 reserves it for the 1px outer outline: `lint` accepts `#000000` on the outline "
        "by default and flags it inside the sprite only when you ask with `--check-interior-black`.",
        "",
        "An unknown name is an `InputError` that lists every bundled palette, so a typo is easy to spot. The same "
        "list comes from the MCP resource `mode8://palettes` and Studio's `GET /api/palettes`.",
        "",
        "## At a glance",
        "",
    ]
    out += table(["Palette", "Colors", "Title"],
                 [[code(p["name"]), len(p["colors"]), prose(p["title"])] for p in pals])
    out += ["## Palettes", ""]
    for p in pals:
        out += [f"### {p['name']}", "", f"**{prose(p['title'])}**, {plural(len(p['colors']), 'color')}."]
        if p["note"]:
            out[-1] += " " + _sentence(prose(p["note"]))
        out.append("")
        if p["names"]:
            out += table(["#", "Hex", "Name"], [[i + 1, code(c), prose(n)] for i, (c, n) in
                                                enumerate(zip(p["colors"], p["names"]))])
        else:
            out += table(["#", "Hex"], [[i + 1, code(c)] for i, c in enumerate(p["colors"])])
    out += [
        "## See also",
        "",
        f"- [Palettes]({LINK['palettes']}) for project palettes and palette locking.",
        f"- [Palette Swaps]({LINK['swaps']}) to recolor sprites onto another palette.",
        "",
    ]
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------------------------------------- driver

PAGES: dict[str, Callable[[], str]] = {
    "cli.md": render_cli,
    "mcp-tools.md": render_mcp,
    "studio-http-api.md": render_studio,
    "python-api.md": render_python_api,
    "output-envelope.md": render_output_envelope,
    "limits.md": render_limits,
    "project-format.md": render_project_format,
    "engine-formats.md": render_engine_formats,
    "bundled-palettes.md": render_bundled_palettes,
}


def render_all() -> dict[str, str]:
    """Every generated page: ``{file name: Markdown text}``."""
    return {name: fn() for name, fn in PAGES.items()}


def stale_pages(directory: Path, pages: dict[str, str] | None = None) -> list[str]:
    pages = render_all() if pages is None else pages
    out = []
    for name, text in pages.items():
        path = directory / name
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            out.append(name)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=f"python {TOOL}", description=__doc__.splitlines()[0])
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--write", action="store_true", help="Write the generated pages")
    group.add_argument("--check", action="store_true", help="Exit 1 if a generated page is missing or stale")
    group.add_argument("--print", metavar="PAGE", dest="page", choices=sorted(PAGES), help="Print one page")
    group.add_argument("--list", action="store_true", help="List the generated pages")
    ap.add_argument("--dir", type=Path, default=REFERENCE_DIR, help="Reference directory (default: %(default)s)")
    args = ap.parse_args(argv)
    if args.list:
        print("\n".join(PAGES))
        return 0
    if args.page:
        sys.stdout.write(PAGES[args.page]())
        return 0
    pages = render_all()
    if args.write:
        args.dir.mkdir(parents=True, exist_ok=True)
        for name, text in pages.items():
            (args.dir / name).write_text(text, encoding="utf-8")
        print(f"wrote {len(pages)} pages to {args.dir}")
        return 0
    stale = stale_pages(args.dir, pages)
    if stale:
        print(f"out of date: {', '.join(stale)}; run: {REGEN}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
