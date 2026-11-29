---
title: Agents and MCP
summary: Run mode8 mcp, wire it into Claude Code or any other MCP client, install SKILL.md, and teach your agent how to react to every exit code and error type.
order: 20
---

# Agents and MCP

Mode 8 was built for coding agents from day one. There are two ways for an agent to drive it: run the **CLI** and read one JSON object per command, or connect to the **MCP server**, `mode8 mcp`, and call its 28 tools directly. This guide sets up both, then covers what matters most for a reliable agent: reading results and reacting to failures.

## The MCP server

`mode8 mcp` runs a [Model Context Protocol](https://modelcontextprotocol.io) server over stdio. It needs the `mcp` extra (`pip install -e ".[mcp]"` in a source checkout). The tools call Mode 8's Python engine in-process, so there is no subprocess per call, and they return:

- **One JSON text block**: the same report the CLI prints, plus a `"tool"` key.
- **Inline PNG previews** whenever the tool produced images (drafts, sprites, contact sheets, animation strips, atlases), so a vision-capable agent can look at what it made.

The server also publishes two read-only resources: `mode8://palettes` (every bundled palette with its hex colors) and `mode8://archetypes` (draft archetypes, tile kinds, animated tile kinds, and every rig's frames and animations).

### The tools

| Group | Tools |
|---|---|
| Pipeline | `mode8_draft`, `mode8_gen`, `mode8_anim`, `mode8_tile`, `mode8_export`, `mode8_lint`, `mode8_pixelize`, `mode8_doctor`, `mode8_verify` |
| Checks and variants | `mode8_check_animation`, `mode8_recolor`, `mode8_fx` |
| Import and maps | `mode8_import`, `mode8_maps` |
| UI and fonts | `mode8_ui`, `mode8_font` |
| Starter projects | `mode8_project_init` |
| Reading a project | `mode8_project_info`, `mode8_project_get_asset` |
| Writing a project | `mode8_project_create_asset`, `mode8_project_save_master`, `mode8_project_save_override` |
| Layers | `mode8_project_layers`, `mode8_project_save_layer`, `mode8_project_edit_layers` |
| History | `mode8_project_history`, `mode8_project_undo`, `mode8_project_redo` |

`mode8_recolor` covers the whole CLI feature, including the Godot palette-swap shader (`shader`, `variants`, `godot_res_prefix`). Parameter names are the snake_case twins of the CLI flags (`out_dir` is `--out-dir`, `project_root` is `--project-root`). Every parameter of every tool is in [MCP tools](../reference/mcp-tools.md), and in `mode8 schema --section mcp`.

## Wiring it into Claude Code

Register the server with the `claude` CLI. Use the full path to `mode8` if it is not on the `PATH` that Claude Code sees (for example the `mode8` inside your virtual environment):

```bash
claude mcp add mode8 -- /path/to/mode8/.venv/bin/mode8 mcp
```

To share the setup with everyone working in a repository, add it to the project's `.mcp.json` instead:

```json
{
  "mcpServers": {
    "mode8": {
      "command": "/path/to/mode8/.venv/bin/mode8",
      "args": ["mcp"]
    }
  }
}
```

Then install the skill, which teaches the agent the pipeline and the contract:

```bash
mkdir -p ~/.claude/skills/mode8
cp SKILL.md ~/.claude/skills/mode8/SKILL.md
```

`SKILL.md` lives at the root of the Mode 8 repository. It works for other agents that read skill files too (T3 Code, Pi, Codex).

## Other MCP clients

Any client that can launch a stdio server works. The recipe is always the same: the command is `mode8` (or its full path) and the only argument is `mcp`. There are no flags.

> [!TIP]
> Relative paths in tool arguments (`out`, `out_dir`, `project_root`, `image_path`, ...) are resolved against the server's working directory, which is wherever the client started it. Pass absolute paths, especially `project_root`, and you never have to wonder.

## What a call looks like

A successful call:

```json
{
  "ok": true,
  "tool": "mode8_draft",
  "out": "drafts/mcp_knight.png",
  "archetype": "knight_right",
  "size": [32, 36]
}
```

(followed by the draft itself as an inline PNG). Arguments are validated against each tool's input schema *before* the tool runs, so a typo never half-runs a tool:

```json
{
  "ok": false,
  "tool": "mode8_draft",
  "error": {
    "type": "InputError",
    "msg": "mode8_draft got unknown argument(s) colour; accepted: archetype, out, palette, size",
    "param": "colour"
  }
}
```

```json
{
  "ok": false,
  "tool": "mode8_gen",
  "error": {"type": "InputError", "msg": "mode8_gen: n must be <= 16, got 99", "param": "n"}
}
```

Failed calls are also flagged as errors at the protocol level (`isError`), so the client knows without reading the JSON. An unknown tool name is an `UnknownToolError` that lists every available tool.

## Using the CLI instead

An agent that can run shell commands can skip MCP entirely. Every CLI command except the two long-running servers (`mcp`, `studio`) prints exactly one JSON object on stdout; diagnostics go to stderr. A typo in a flag is a `UsageError` carrying that subcommand's usage line, never a silent default:

```bash
$ mode8 lint --sise 3
{"ok": false, "error": {"type": "UsageError", "msg": "unrecognized arguments: --sise", "usage": "usage: mode8 lint [-h] [--size SIZE] [--palette PALETTE] [--draft DRAFT]\n                  [--min-iou MIN_IOU] [--max-colors MAX_COLORS]\n                  [--check-interior-black] [--no-allow-outline-black] [--fix]\n                  [--out OUT] [--metric {redmean,oklab}] [--quality]\n                  [--quality-strict] [--quality-rules QUALITY_RULES]\n                  sprite"}}
```

Pick the CLI for pipelines on loose files and CI. Pick the MCP project tools whenever a human might have the same project open in the Studio, because only they journal the edit and check for conflicts (see [humans and agents](../concepts/humans-and-agents.md)).

## Reacting to results

Teach your agent to branch on fields, never on message wording. On the CLI the exit code says it all; over MCP read `ok`, `pass` and `error.type`.

| Exit | Meaning | What the agent should do |
|---|---|---|
| `0` | Done. `ok: true`, and any `pass` is true. | Continue. |
| `1` | The command ran but a check failed: `ok: true`, `pass: false`. Lint, verify, `--quality-strict`, doctor, gen / inpaint / cast lint, autotile, UI and starter lint, a failed setup download. | Read `errors`, `issues`, `failed_assets` or `hints`, fix the art or the environment, run again. Never retry unchanged. |
| `2` | Bad input; nothing was written. | Fix the arguments. Never retry unchanged. |
| `3` | A runtime or backend error. | Report it. Retry only transient backend trouble (ComfyUI busy or restarting). |

And for the specific error types:

| `error.type` | Exit | Reaction |
|---|---|---|
| `UsageError` | 2 | Bad command line. Read `error.usage`. |
| `InputError` | 2 | A bad value. `error.param` names the option when known; fix that value. A value over a [limit](../reference/limits.md) is reported this way too: choose a smaller value. |
| `NotFoundError` | 2 | A missing file, project, asset, layer, job or palette (`error.path`, `error.asset`, `error.layer_id`). Check the path, or list the assets first. |
| `NothingToUndoError`, `NothingToRedoError` | 2 | Check `can_undo` / `can_redo` before undoing. |
| `AssetExistsError` | 2 | Creating or importing an asset whose name is taken (`error.asset`, `error.path`). Pick another name, or edit the existing asset. |
| `ConflictError` | 3 | Someone (usually the human) changed the file. Re-read, re-apply your edit on the new pixels, write with the new `expected_sha256`. Never drop `expected_sha256`. |
| `LayeredAssetError` | 3 | The asset has layers. Edit one layer with `mode8_project_save_layer`; flatten only on an explicit human request. |
| `ProjectVersionError` | 3 | The project is from a newer Mode 8. Tell the user to upgrade; never edit `mode8.toml`'s `version`. |

A failure reported *inside* a successful document (a doctor probe, a gen candidate, a Studio job) is under `failure: {type, msg}`, not `error`. The key `error` only ever means the envelope above. For example, `mode8_doctor` with ComfyUI down:

```json
{
  "ok": true,
  "tool": "mode8_doctor",
  "pass": false,
  "reachable": false,
  "comfy_url": "http://127.0.0.1:8188",
  "presets": {"kleinedit": false, "zctrl": false, "style": false},
  "missing_nodes": {},
  "missing_models": [],
  "hints": ["Start ComfyUI (e.g. `python main.py --listen 127.0.0.1 --port 8188`) or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url (tried http://127.0.0.1:8188)."],
  "failure": {"type": "URLError", "msg": "<urlopen error [Errno 111] Connection refused>"}
}
```

`mode8_gen` and `mode8_doctor` take a `comfy_url` argument when ComfyUI runs somewhere other than the default; otherwise they use `COMFY_URL`, then the project's `mode8.toml`, as described in [Set up ComfyUI](../getting-started/comfyui-setup.md#pointing-mode-8-at-another-comfyui). When an agent sees that report, it should stay on the CPU-only tools (draft, tile, anim, export, recolor, fx, ui, font, import, lint, verify, layers and starter projects) and tell the user generation is unavailable.

## Rules of thumb for agents

1. **Ask the contract, don't guess.** `mode8 schema` (or one `--section`) lists every flag and parameter. Unknown arguments are refused, never ignored.
2. **Draft before you generate characters,** and pick an `--art-type` first. See [drafts, rigs and parts](../concepts/drafts-rigs-and-parts.md).
3. **Animate the master, never diffuse frames one by one.** Use `mode8_anim`.
4. **Use deterministic tools for variants and effects:** `mode8_recolor` for palette swaps, `mode8_fx` for VFX, `mode8_ui` and `mode8_font` for UI and text.
5. **Lint every asset against the palette it was made with,** and look at the previews.
6. **In a project, write through `mode8_project_*` with `expected_sha256`,** and keep `respect_pins` on.
7. **Ignore report keys you don't know.** Minor releases only add keys, so new ones are safe to skip.

## See also

- [Humans and agents](../concepts/humans-and-agents.md): the co-editing model and a real conflict
- [MCP tools reference](../reference/mcp-tools.md)
- [Output envelope](../reference/output-envelope.md)
- [Stability and versioning](../reference/stability-and-versioning.md)
