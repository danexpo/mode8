---
title: Projects
summary: How a Mode 8 project is laid out on disk, from mode8.toml and asset folders to sidecars, the journal and the format version guard.
order: 10
---

# Projects

A Mode 8 project is a plain folder of PNGs, small JSON files and one TOML file. There is no database and no binary blob: everything is diffable in git, and a human in the Studio, an agent over MCP and a script on the CLI all read and write the same files. This page walks through what lives where and why.

Many commands (`draft`, `tile`, `lint`, `export` and others) also work on loose files outside any project. You need a project when you want the Studio, journaled co-editing, undo and redo, layers or per-frame overrides.

## Creating a project

```bash
$ mode8 init ./my-game
{"ok": true, "project_root": ".../my-game", "created": true, "config": {"name": "my-game", "version": 1, "default_palette": "nes_crimson_hero", "default_size": [32, 36], "comfy_url": "http://127.0.0.1:8188"}}
```

`mode8 studio DIR` and `mode8 import ... --project-root DIR` also create the project if it does not exist yet. For a project that comes with art already in it, see [starter templates](../getting-started/starter-templates.md).

## The layout

```text
my-game/
├── mode8.toml                    project config
├── palettes/                     project palettes (<name>.gpl)
├── assets/
│   └── hero/                     one folder per asset
│       ├── master.png            the canonical sprite
│       ├── master.m8.json        the provenance sidecar
│       ├── draft.png             optional 1x pose draft
│       ├── parts.png             optional part-label map
│       ├── pins.png              optional pin mask
│       ├── rig.json              optional custom rig
│       ├── layers/               optional layer stack (layers.json + one PNG per layer)
│       ├── frames/<frame>.png    animation frames (derived)
│       └── overrides/<frame>.png sparse per-frame hand edits
└── .mode8/
    ├── history.jsonl             the operation journal
    ├── snapshots/<sha256>.png    content-addressed copies for undo / redo
    ├── candidates/               retained generation candidates (git-ignored)
    └── lock                      a lock file for safe concurrent writes (git-ignored)
```

Anything else you put in the folder (`exports/`, `drafts/`, scratch files) is yours. Mode 8 leaves it alone.

## mode8.toml

A flat TOML file with five keys:

```toml
name = "my-game"
version = 1
default_palette = "nes_crimson_hero"
default_size = [32, 36]
comfy_url = "http://127.0.0.1:8188"
```

| Key | Meaning |
|---|---|
| `name` | Project name (default: the folder name). |
| `version` | Project format version. See [the format version guard](#the-format-version-guard). |
| `default_palette` | Palette that new assets use: a bundled palette name, a palette file path, or the name of a project palette in `palettes/`. |
| `default_size` | Size of new assets, `[width, height]`. |
| `comfy_url` | The ComfyUI server the Studio talks to. |

Set them when you create the project with `--name`, `--default-palette`, `--default-size` and `--comfy-url`. After that, edit the file directly. `mode8 init` never rewrites an existing config: running it again with a different value is refused with an `InputError` that lists the conflicts.

```bash
$ mode8 init my-game --default-size 16x16
{"ok": false, "error": {"type": "InputError", "msg": ".../my-game/mode8.toml already exists and differs from --default-size [16, 16] (mode8.toml default_size = [32, 36]); init never rewrites an existing config -- edit mode8.toml instead", "path": ".../my-game/mode8.toml", "conflicts": {"--default-size": {"key": "default_size", "given": [16, 16], "config": [32, 36]}}}}
```

Running `mode8 init` again *without* conflicting values is harmless: it reports `"created": false` and fills in any missing folders.

## Assets and masters

Every folder in `assets/` that contains a `master.png` is an asset. Its folder name is its name.

`master.png` is **the** sprite: an RGBA PNG that is always engine-ready. Everything else in the folder either explains where it came from or is derived from it:

- **`draft.png`**: the 1x pose the master was generated from (see [drafts, rigs and parts](drafts-rigs-and-parts.md)).
- **`parts.png`** and **`rig.json`**: the painted part map and an optional custom rig that drive animation.
- **`pins.png`**: a mask of hand-painted pixels. A pixel with alpha 128 or more is *pinned*, and AI regeneration (inpaint, accepted candidates with `respect_pins`) leaves it exactly as you painted it. The Studio pins your hand edits automatically.
- **`frames/`**: animation frames derived from the master by a rig. They can always be regenerated.
- **`overrides/`**: your hand fixes to individual frames, stored sparsely so they survive re-rigging (see below).
- **`layers/`**: an optional layer stack. When it exists, `master.png` is always the flattened stack. See [layers and history](layers-and-history.md).

### Sparse frame overrides

An override PNG has the same size as its frame, and each pixel's alpha says what to do:

| Override alpha | Effect on the frame pixel |
|---|---|
| `0` | **Inherit**: keep the rig's pixel |
| `1` | **Erase**: force it fully transparent |
| `2` and above | **Paint**: use the override's RGBA as is |

So a fix is usually a handful of opaque pixels on an otherwise empty image. When you re-rig the master, the new frames are generated and your overrides are composed back on top.

### Stale frames

If you change the master, part map or rig after the frames were made, the frames are *stale*. Asset summaries report `"stale": true` (in the Studio, over MCP and in undo reports), which is your cue to re-rig. Re-rigging is cheap and never touches your overrides.

## The sidecar: master.m8.json

Each asset's sidecar records where its master came from (its provenance). The keys are frozen in the contract (`mode8 schema --section project`). The core keys are always present:

| Key | Meaning |
|---|---|
| `schema` | Sidecar schema id, `mode8.asset/1` |
| `name`, `size` | Asset name and canvas size |
| `palette` | Palette the asset is locked to (or `null`) |
| `sha256` | SHA-256 of `master.png` |
| `prompt`, `preset`, `seed` | How the accepted master was generated (or `null`) |
| `draft` | `"draft.png"` or `null` |
| `input_hashes` | SHA-256 of the inputs the master was derived from |
| `lint` | The last recorded lint report (or `null`) |
| `created_at` | Creation time (ISO-8601 UTC) |

Optional keys appear when they apply: `art_type`, `archetype`, `facing`, `frames` (the rig output record, including `animations`, the timing that Studio and `mode8 export --animations` use), `overrides`, `parts_legend`, `import`, `job`, `ui`, `starter` and `tile_kind`. `updated_at` is bookkeeping.

Here is part of the platformer starter's hero sidecar:

```json
{
  "archetype": "knight_right",
  "art_type": "sprite",
  "draft": "draft.png",
  "facing": "right",
  "frames": {
    "animations": {
      "attack": {"fps": 10, "frames": ["windup", "attack"], "loop": false},
      "idle": {"fps": 4, "frames": ["idle"], "loop": true},
      "walk": {"fps": 8, "frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "loop": true}
    },
    "rig": "humanoid"
  },
  "name": "hero",
  "palette": "nes_master_gothic",
  "schema": "mode8.asset/1",
  "size": [32, 36],
  "starter": "platformer"
}
```

(Trimmed. The real file also lists every frame's SHA-256, the input hashes and the timestamps.)

> [!TIP]
> Because the sidecar carries the animation timing, you can export any project asset with its recorded fps and loop flags: `mode8 export assets/hero/frames --animations assets/hero/master.m8.json ...`.

## The journal and snapshots

Every change to an asset made through Mode 8 (Studio, MCP project tools, `mode8 layers`, `mode8 import`, starter templates) is a *transaction*. It copies each touched file into `.mode8/snapshots/` under its SHA-256, then appends one line to `.mode8/history.jsonl` saying who did what:

```json
{"id": "20261129T132346407001-76ab443d", "ts": "2026-11-29T13:23:46.407Z", "actor": "human", "op": "studio_edit", "asset": "heart", "target_file": "assets/heart/master.png", "before_sha256": "4a3822ce...", "after_sha256": "a7331434...", "files": [...], ...}
```

The actor is always one of `human`, `agent` or `cli`. Because snapshots are content-addressed, undo and redo are exact, and they work across actors. [Layers and history](layers-and-history.md) shows them in action.

Derived `frames/` are not journaled, since they can always be regenerated. `.mode8/candidates/` and `.mode8/lock` are listed in `.mode8/.gitignore`. Commit the rest of `.mode8/` if you want your history to travel with the project.

## Project palettes

`palettes/` holds palettes that belong to this project: one copied by a starter template, one extracted by `mode8 import`, or one you made or imported in the Studio's palette editor. Studio, the MCP project tools and `mode8 import --palette` find them by bare name. Other CLI `--palette` flags take a bundled name or a file path, so pass a project palette as a path: `--palette palettes/swamp.gpl`. See [palettes](palettes.md).

## The format version guard

`version` in `mode8.toml` is the project *format* version, currently `1`. A Mode 8 that finds a newer version (or a version that is not a positive integer) refuses to touch the project instead of guessing:

```bash
$ mode8 layers list --project-root newer-game --asset hero
{"ok": false, "error": {"type": "ProjectVersionError", "msg": "project format version 2 in .../newer-game/mode8.toml is newer than this Mode 8 supports (version 1); upgrade Mode 8 to open this project", "path": ".../newer-game/mode8.toml", "project_version": 2, "supported_version": 1}}
```

That is exit `3` on the CLI and HTTP 409 in the Studio. A long-running Studio re-checks whenever `mode8.toml` changes, so it also stops writing if someone bumps the version under it. A missing `version` means the current format.

> [!IMPORTANT]
> The fix for `ProjectVersionError` is always to upgrade Mode 8. Never lower `version` by hand: the newer format may hold data an older Mode 8 would silently drop.

## See also

- [Layers and history](layers-and-history.md): layer stacks, undo and redo, conflicts
- [Humans and agents](humans-and-agents.md): co-editing the same project
- [Project format reference](../reference/project-format.md): the complete frozen format
- [Importing art](../guides/importing-art.md): turn existing sheets and Aseprite files into assets
