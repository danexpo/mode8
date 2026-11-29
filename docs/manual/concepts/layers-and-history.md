---
title: Layers and History
summary: Layer stacks, the shared undo/redo journal, and the SHA-256 checks that stop two editors from overwriting each other.
order: 50
---

# Layers and History

Three features keep a Mode 8 project safe to edit, by hand and by machine. **Layer stacks** let you keep a scar, a hat or a shading pass separate from the base sprite. The **journal** records every change so that any edit can be undone exactly. **Conflict detection** makes a write fail loudly, instead of silently clobbering pixels, when someone else changed the file first. All three are shared by the Studio, the MCP project tools and the `mode8 layers` command.

## Layer stacks

Any project asset can become a stack of up to 32 layers. The stack lives in `assets/<name>/layers/`: a `layers.json` that lists the layers bottom to top, and one PNG per layer.

The golden rule: **`master.png` is always the flattened stack.** Every export, lint and animation step keeps working on `master.png` as before, unaware of the layers. Each layer operation updates the layer files *and* re-flattens the master as one undoable step.

### Adding a layer

Add a layer from a PNG of exactly the asset's canvas size (or leave out `--image-path` for a blank one). A flat asset becomes a stack automatically: its current pixels become the `base` layer.

```bash
$ mode8 layers add --project-root . --asset hero --image-path edits/scar.png --name Scar
{"ok": true, "action": "add", "asset": "hero", "sha256": "4c29c00e...", "previous_sha256": "a6afc5aa...", "entry_id": "20261129T132404872740-367766f0", "layers": [{"id": "base", "name": "Base", "file": "base.png", "visible": true, "opacity": 255, "sha256": "a6afc5aa..."}, {"id": "layer-1", "name": "Scar", "file": "layer-1.png", "visible": true, "opacity": 255, "sha256": "f76663ac..."}], "layer_id": "layer-1", "index": 1}
```

`sha256` is the new master's hash, `previous_sha256` the old one, and `entry_id` the journal entry this edit created. New layers go on top unless you pass `--position bottom`, `above:<id>` or `below:<id>`. `--layer-id` picks the id yourself (the default is `layer-N`), and `--opacity 0..255` and `--hidden` set the initial properties.

### Inspecting the stack

```bash
$ mode8 layers list --project-root . --asset hero
{"ok": true, "asset": "hero", "layered": true, "layer_count": 2, "layers": [{"id": "base", "name": "Base", "visible": true, "opacity": 255, "file": "base.png", "sha256": "a6afc5aa..."}, {"id": "layer-1", "name": "Scar", "visible": true, "opacity": 255, "file": "layer-1.png", "sha256": "f76663ac..."}], "master_sha256": "4c29c00e...", "can_undo": true, "can_redo": false}
```

For a flat asset, the same command says `"layered": false, "layer_count": 0, "layers": null`. This is the same shape as the MCP tool `mode8_project_layers` and the Studio's layers route. `layers list` only reads, so it refuses the editing flags (`--expected-sha256`, `--actor`) with an `InputError` (exit `2`) rather than ignoring them.

### Editing layers

| Command | Does |
|---|---|
| `mode8 layers set --layer-id ID` | Change a layer's pixels (`--image-path`), `--name`, `--opacity`, `--visible` / `--hidden` |
| `mode8 layers reorder --order a,b,c` | Reorder the whole stack, bottom to top (list every id) |
| `mode8 layers merge-down --layer-id ID` | Merge a layer into the one below it |
| `mode8 layers delete --layer-id ID` | Delete a layer (never the last one) |
| `mode8 layers flatten` | Drop the stack and keep the flattened master |

Every one of them (and `layers add`) takes `--project-root` and `--asset`, plus `--actor human|agent|cli` (default `cli`) for the journal, and the conflict checks described below. Edit reports carry an `action`: `add`, `set`, `delete`, `reorder`, `merge_down` or `flatten`.

Over MCP the same operations are `mode8_project_save_layer` (paint or add one layer) and `mode8_project_edit_layers` (`action` `init`, `set`, `reorder`, `delete`, `duplicate`, `merge_down` or `flatten`). In the Studio they are the buttons of the Layers panel.

### Don't write a layered master directly

Because the master is derived from the stack, writing `master.png` of a layered asset would be lost on the next re-flatten. So Mode 8 refuses, with a `LayeredAssetError`:

```json
{
  "ok": false,
  "tool": "mode8_project_save_master",
  "error": {
    "type": "LayeredAssetError",
    "msg": "asset 'hero' has 2 layers; edit a layer or pass on_layers='flatten'",
    "layered": true,
    "asset": "hero",
    "layer_count": 2,
    "hint": "this asset has a layer stack: pass on_layers='flatten' to mode8_project_save_master to replace the master and drop the layers (one undo restores them), or edit a single layer with mode8_project_save_layer"
  }
}
```

Edit one layer instead. Pass `on_layers="flatten"` only when you really mean to throw the layers away (and even then, one undo brings them back). On the CLI, never overwrite `master.png` or `layers/*.png` by hand; use `mode8 layers`.

### Layers and Aseprite

Layer stacks round-trip with Aseprite: `mode8 import art/wolf.aseprite --name wolf --layers keep` keeps the Aseprite layers as the asset's stack, and `mode8 aseprite export --project-root . --asset wolf --layered --out wolf_layers.aseprite` writes the stack back as real Aseprite layers. See [Aseprite](../guides/aseprite.md).

## History: the journal

Every change made through Mode 8 is appended to `.mode8/history.jsonl`, with before and after snapshots of each touched file stored by SHA-256 in `.mode8/snapshots/`. Read an asset's history with the MCP tool `mode8_project_history` (or the Studio's history route):

```json
{
  "ok": true,
  "tool": "mode8_project_history",
  "asset": "heart",
  "count": 3,
  "entries": [
    {"id": "20261129T132344561243-2e36b442", "ts": "2026-11-29T13:23:44.561Z", "actor": "cli", "op": "create_asset", "target_file": "assets/heart/master.png", "before_sha256": null, "after_sha256": "4a3822ce...", "files": ["assets/heart/master.png"], ...},
    {"id": "20261129T132346407001-76ab443d", "ts": "2026-11-29T13:23:46.407Z", "actor": "human", "op": "studio_edit", "target_file": "assets/heart/master.png", "before_sha256": "4a3822ce...", "after_sha256": "a7331434...", "files": ["assets/heart/pins.png", "assets/heart/master.png"], "meta": {"pins_changed": 1}, ...},
    {"id": "20261129T132354724540-66f6a13a", "ts": "2026-11-29T13:23:54.724Z", "actor": "agent", "op": "agent_edit", "target_file": "assets/heart/master.png", "before_sha256": "a7331434...", "after_sha256": "34995090...", "files": ["assets/heart/master.png"], ...}
  ],
  "can_undo": true,
  "can_redo": false
}
```

Here a starter template created the heart (`cli`), a person painted on it in the Studio (`human`, which also pinned the painted pixel in `pins.png`), and then an agent saved its own edit (`agent`). Every entry says which files changed from which hash to which.

## Undo and redo

Undo and redo work **per asset**, and they are shared: one stack per asset, whoever made the edits. Undo always reverts the most recent not-yet-undone change to that asset, whichever actor made it. In the Studio that is <kbd>Ctrl</kbd>+<kbd>Z</kbd> and <kbd>Ctrl</kbd>+<kbd>Y</kbd>; over MCP it is `mode8_project_undo` and `mode8_project_redo`:

```json
{
  "ok": true,
  "tool": "mode8_project_undo",
  "action": "undo",
  "asset": "heart",
  "entry_id": "20261129T132354758099-193ee7b9",
  "undoes": "20261129T132354724540-66f6a13a",
  "op": "agent_edit",
  "actor": "agent",
  "sha256": "a7331434...",
  "drift": [],
  "exists": true,
  "summary": {"name": "heart", "master_sha256": "a7331434...", "stale": false, "can_undo": true, "can_redo": true, ...},
  "lint": {"pass": true, ...},
  "can_undo": true,
  "can_redo": true
}
```

The undo restored the human's version (`a7331434...`). Things to know:

- **Undo is itself journaled.** It appends a new entry (`entry_id`) that says what it `undoes`; history is never rewritten.
- **A layer operation is one step.** Undoing a layer edit restores the layer files, `layers.json` and the master together.
- **`drift`** lists files that changed *outside* Mode 8 since that entry (say, overwritten by another program). The undo still restores them, and tells you.
- **A new edit clears redo**, as in any editor.
- **Nothing to undo** is an input error, not a crash: `NothingToUndoError` or `NothingToRedoError`, with `can_undo` and `can_redo` so you can check first.

```json
{"ok": false, "tool": "mode8_project_redo", "error": {"type": "NothingToRedoError", "msg": "nothing to redo for asset 'slime'", "asset": "slime", "can_undo": true, "can_redo": false}}
```

The CLI has no undo command; use the Studio or MCP.

## Conflict detection

Undo protects you from your own mistakes. Conflict detection protects you from someone else's timing. Every write can carry the SHA-256 you *expect* the file to have:

- `--expected-sha256` on every `mode8 layers` command (the master's hash), plus `--expected-layer-sha256` on `layers set` (that layer's hash).
- `expected_sha256` (and `expected_layer_sha256`) on the MCP project tools and Studio routes.

If the file changed since you read it, the write is refused with a `ConflictError` and nothing is touched:

```bash
$ mode8 layers set --project-root . --asset hero --layer-id layer-1 --opacity 128 --expected-sha256 a6afc5aa50dd5b06197ca898927e9e8521bb483d8e9ad8fc59a78ea72111f72a
{"ok": false, "error": {"type": "ConflictError", "msg": "conflict on assets/hero/master.png: expected sha256 a6afc5aa..., found 4c29c00e...", "conflict": true, "path": "assets/hero/master.png", "expected_sha256": "a6afc5aa50dd5b06197ca898927e9e8521bb483d8e9ad8fc59a78ea72111f72a", "actual_sha256": "4c29c00eea430da6e8f3c41f7165435d1eb570fe2d3fad540f20c6d4daa4f27e"}}
```

That is exit `3` on the CLI and HTTP 409 in the Studio. The recovery is always the same:

1. Re-read the asset (`mode8 layers list`, or `mode8_project_get_asset` over MCP) to get the current pixels and hash.
2. Re-apply your change on top of the *new* pixels.
3. Write again with the new hash as `expected_sha256`.

> [!WARNING]
> Never "fix" a conflict by dropping `expected_sha256`. That turns a safe write into one that can silently erase someone's work. [Humans and agents](humans-and-agents.md) walks through a real conflict between the Studio and an agent.

## Errors at a glance

| Situation | `error.type` | CLI exit |
|---|---|---|
| The file changed since you read it | `ConflictError` | 3 |
| Writing the master of a layered asset | `LayeredAssetError` | 3 |
| Unknown asset, layer id, or an asset without layers | `NotFoundError` | 2 |
| Nothing to undo or redo | `NothingToUndoError`, `NothingToRedoError` | 2 |
| Creating or importing an asset whose name is taken | `AssetExistsError` | 2 |
| A newer project format | `ProjectVersionError` | 3 |

```bash
$ mode8 layers delete --project-root . --asset hero --layer-id layer-9
{"ok": false, "error": {"type": "NotFoundError", "msg": "unknown layer id 'layer-9'; layers: ['base', 'layer-1']", "layer_id": "layer-9"}}
```

## See also

- [Humans and agents](humans-and-agents.md): co-editing in practice
- [Projects](projects.md): where the journal and snapshots live
- [The Studio](../guides/studio.md): the Layers panel and undo
- [Output envelope](../reference/output-envelope.md): every error type and exit code
