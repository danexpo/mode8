---
title: Humans and Agents
summary: How a person in the Studio and a coding agent over MCP co-edit the same project files safely, and why Mode 8 is built agent-first.
order: 60
---

# Humans and Agents

Most art tools assume one person at one keyboard. Mode 8 assumes a team: maybe you in the Studio, a coding agent such as Claude Code wiring sprites into your game, and a CI script exporting atlases, all touching the same project at once. This page explains how that works without anyone's pixels getting lost, and why Mode 8 was designed for agents from the start.

## Why agent-first

Coding agents are good at pipelines and bad at guessing. Mode 8 gives them a surface they never have to guess about:

- **One JSON object per command.** Every CLI command prints exactly one JSON document on stdout. The MCP tools return the same reports, plus inline PNG previews so a vision-capable agent can *look* at a sprite, contact sheet or atlas.
- **Branch on fields, not on prose.** Success is `"ok": true`; checks add a top-level `"pass"`; failures are `{"ok": false, "error": {"type", "msg", ...}}`. An agent decides what to do from `ok`, `pass` and `error.type`, never by parsing a message.
- **Stable exit codes** with fixed meanings: `0` done, `1` a check failed (fix the art, re-run), `2` bad input (fix the arguments, never retry unchanged), `3` a runtime or backend error (report it; retry only transient backend trouble).
- **A self-describing contract.** `mode8 schema` lists every command, flag, MCP tool, Studio route, exit code, format and limit. Since 1.0.0 it is frozen under Semantic Versioning, so an agent's knowledge does not rot between minor releases.
- **One name per concept.** A CLI flag is always the kebab-case of the MCP parameter and the Studio field: `--project-root` / `project_root`, `--layer-id` / `layer_id`, `--expected-sha256` / `expected_sha256`.
- **Deterministic by default.** Drafts, tiles, rigs, palette swaps, VFX, UI kits and exports give identical output for identical input, so an agent can rebuild and diff.

[Agents and MCP](../guides/agents-and-mcp.md) covers the practical side: wiring `mode8 mcp` into a client and reacting to each exit code.

## Same files, three doors

There is no hidden state. A project is a folder (see [projects](projects.md)), and every door into it ends at the same files:

| Who | Door | Journal actor |
|---|---|---|
| You | `mode8 studio`, the browser editor | `human` |
| An agent | `mode8 mcp`, the `mode8_project_*` tools | `agent` |
| Scripts and starters | `mode8 layers`, `mode8 import`, `mode8 init --template` | `cli` (`mode8 layers --actor` can say otherwise) |

The Studio watches the project folder. When an agent saves a sprite, the open canvas updates live. When you paint, the agent sees the new pixels and the new hash the next time it reads the asset.

## The safe-write loop

Three rules make co-editing safe:

1. **Read before you write**, and remember the master's SHA-256.
2. **Write with `expected_sha256`.** If the file changed in the meantime, the write is refused with a `ConflictError` instead of overwriting someone else's work.
3. **Write through the journal.** Every journaled write can be undone by anyone.

Here is a real session. An agent wants to add one red pixel to the platformer starter's heart, while a person is painting the same heart in the Studio.

**The agent reads the asset.** `mode8_project_get_asset` returns the size, palette, frames, undo state, a lint report and the master's hash:

```json
{
  "ok": true,
  "tool": "mode8_project_get_asset",
  "name": "heart",
  "path": "assets/heart",
  "size": [12, 14],
  "palette": "nes_master_gothic",
  "master_sha256": "4a3822ce8f8cbe2166522d89f3fc13c844c1bfab4185cb5ba31e4f6826a68ccd",
  "layers": null,
  "frames": [],
  "stale": false,
  "can_undo": true,
  "can_redo": false,
  ...
}
```

**Meanwhile, the person paints a highlight in the Studio.** The Studio saves it as a `human` edit, pins the hand-painted pixel, and the master's hash becomes `a7331434...`.

**The agent saves its edit,** passing the hash it read:

```json
{"project_root": ".", "asset": "heart", "image_path": "edits/heart_agent.png", "expected_sha256": "4a3822ce8f8cbe2166522d89f3fc13c844c1bfab4185cb5ba31e4f6826a68ccd"}
```

Mode 8 refuses, because the file is no longer what the agent saw:

```json
{
  "ok": false,
  "tool": "mode8_project_save_master",
  "error": {
    "type": "ConflictError",
    "msg": "conflict on assets/heart/master.png: expected sha256 4a3822ce..., found a7331434...",
    "conflict": true,
    "path": "assets/heart/master.png",
    "expected_sha256": "4a3822ce8f8cbe2166522d89f3fc13c844c1bfab4185cb5ba31e4f6826a68ccd",
    "actual_sha256": "a7331434baee69af029d951f55f8e8b524f681317c7f1c9fc4a7b74278798d32"
  }
}
```

**The agent recovers the right way:** it re-reads the asset, paints its pixel on top of the *person's* version, and saves again with the new hash. This time it succeeds:

```json
{
  "ok": true,
  "tool": "mode8_project_save_master",
  "asset": "heart",
  "sha256": "34995090520366b8dc57d53cd1b90848d0c3bb271c6190152a9848cb37e1a19c",
  "previous_sha256": "a7331434baee69af029d951f55f8e8b524f681317c7f1c9fc4a7b74278798d32",
  "entry_id": "20261129T132354724540-66f6a13a",
  "op": "agent_edit",
  "respect_pins": true,
  "pinned_pixels": 1,
  "pinned_preserved": 0,
  "stale": false,
  "can_undo": true,
  "can_redo": false,
  "lint": {"pass": true, ...}
}
```

Both edits survive, the journal shows who did what (`cli` created the heart, `human` painted, `agent` painted), and either of them can undo the agent's change with one click or one tool call. See [layers and history](layers-and-history.md#history-the-journal) for that history and the undo.

> [!IMPORTANT]
> An agent must never "solve" a conflict by dropping `expected_sha256` and writing again. The conflict is the system working: it means a human just changed the art.

## Pins: hand-painted pixels are sacred

A person's careful pixel work should survive the next AI pass. The Studio pins hand edits automatically in the asset's `pins.png` mask (the Master tab says so: "hand edits are auto-pinned so they survive AI regeneration"). `mode8_project_save_master` and `mode8_project_save_layer` keep `respect_pins` on by default, so pinned pixels are restored after the agent's write, and the report counts them (`pinned_pixels`, `pinned_preserved`). On the CLI, `mode8 inpaint --pins` does the same for masked regeneration.

## Layers: edit one, not the master

If an asset has a layer stack, its master is derived from the layers. An agent that tries to overwrite it gets a `LayeredAssetError`. The polite move is to add or paint *one* layer (`mode8_project_save_layer`, with `expected_sha256` and `expected_layer_sha256`), which also leaves the person's own layers untouched. Flattening (`on_layers="flatten"`) is for when the human explicitly asks for it.

## Things that break the contract

These all work, technically, but bypass the journal and the conflict check:

- Writing `master.png`, `layers/*.png` or a sidecar directly with an image library or a shell command while the project is in use.
- Editing `mode8.toml`'s `version`.
- Retrying a write without `expected_sha256` after a conflict.

If someone does write a file behind Mode 8's back, the Studio still picks up the change, and the next undo reports the file under `drift` so nobody is surprised. But the change itself has no journal entry, so it cannot be undone.

## Agents and the CLI-only workflow

Not every agent needs a project. For pipelines (generate, animate, export, verify in CI), plain CLI commands on loose files are perfect, and their exit codes are the whole interface. Switch to the `mode8_project_*` tools as soon as a human might have the same project open in the Studio.

## See also

- [Agents and MCP](../guides/agents-and-mcp.md): wiring the MCP server into Claude Code and other clients
- [Layers and history](layers-and-history.md): undo, redo and conflicts in detail
- [The Studio](../guides/studio.md): the human side of the collaboration
- [Output envelope](../reference/output-envelope.md)
