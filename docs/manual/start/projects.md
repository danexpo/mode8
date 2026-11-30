---
title: Projects
summary: What a Mode 8 project is, what each file in it does, and which settings every command inside it picks up.
order: 60
---

# Projects

A project is a plain folder you can commit to git: a `mode8.toml`, one folder per asset, the project's palettes, and a hidden history that makes every edit undoable. The Studio, the CLI and coding agents all work on the same folder at the same time.

You do not need a project to use Mode 8: every command also works on loose PNG files. A project adds three things: defaults (palette, sprite size, ComfyUI address) that every command inside it uses, assets that remember how they were made, and a shared history of edits.

## Make one

```bash
$ mode8 init my-game
✓ Created project my-game/
  palette nes_crimson_hero · new assets 64x72 · ComfyUI http://127.0.0.1:8188

Next:
  cd my-game
  mode8 draft knight_right --out drafts/hero.png
  mode8 studio .
  mode8 doctor   # check the local AI setup for mode8 gen
```

```bash
$ cat my-game/mode8.toml
name = "my-game"
version = 1
default_palette = "nes_crimson_hero"
default_size = [64, 72]
comfy_url = "http://127.0.0.1:8188"
```

| Setting | What it does |
|---|---|
| `name` | The project's name (default: the folder name, or `--name`) |
| `version` | The project format version; see [below](#the-format-version) |
| `default_palette` | The palette every command inside the project uses when you give none (`--default-palette`) |
| `default_size` | The size of new sprites and drafts (`--default-size`) |
| `comfy_url` | Where ComfyUI runs (`--comfy-url`); see [Set up local AI](ai-setup.md#use-a-comfyui-on-another-machine) |

You can edit the file by hand. `mode8 init --template NAME` makes a project that is already full of art; see [Starters](starters.md).

## Settings follow you around

Any command run inside the project folder, or below it, finds the nearest `mode8.toml` and uses its settings. The summary says when it did:

```bash
$ cd my-game
```

```bash
$ mode8 draft slime --out drafts/slime.png
✓ Drafted slime (48x40) → drafts/slime.png
  palette nes_crimson_hero from mode8.toml

Next:
  mode8 gen 'slime, side view' --draft drafts/slime.png --out sprites/slime.png   # needs ComfyUI
  mode8 studio .
```

A flag always wins over the project: `--palette gameboy_dmg` draws in that palette whatever `mode8.toml` says.

## Inside a project

A starter shows every part of a project in use:

```bash
$ mode8 init town --template topdown
✓ Created the topdown starter in town/
  16 assets · palette snes_16bit_overworld · lint 16/16 passed
  hero, slime, grass, dirt, water, tree, signpost, chest, heart, coin, +1 more + 5 UI pieces
  UI kit → town/godot/art/ui/ · font → town/godot/art/font/
  Godot project → town/godot/ (runs main.tscn)

Next:
  cd town
  godot -e --path godot
  mode8 studio .
  mode8 export assets/hero/frames --out-dir godot/art/hero --name hero --formats godot,godot_scene --animations assets/hero/master.m8.json
```

```bash
$ cd town
```

```bash
$ ls -a . assets/hero .mode8
.:
.  ..  .mode8  README.md  assets  godot  mode8.toml  palettes  preview.png

.mode8:
.  ..  .gitignore  candidates  history.jsonl  lock  snapshots

assets/hero:
.  ..  draft.png  frames  master.m8.json  master.png
```

| Path | What it holds |
|---|---|
| `mode8.toml` | The settings above |
| `palettes/` | The project's own palettes, as GIMP `.gpl` files. A palette here can be named on any command like a bundled one; see [Palettes](../make/palettes.md) |
| `assets/<name>/master.png` | The asset's approved image, the one everything else is made from |
| `assets/<name>/master.m8.json` | The sidecar: what the asset is and how it was made (below) |
| `assets/<name>/draft.png` | The draft it was generated from, when there is one |
| `assets/<name>/frames/` | Its animation frames, one PNG per frame |
| `assets/<name>/parts.png`, `pins.png`, `layers/`, `overrides/` | When used: the [part map](../make/animation.md), the pinned pixels AI keeps, the [layer stack](../agents/co-editing.md#layers) and hand-fixed frames |
| `.mode8/history.jsonl` | The journal: one line per edit, by whom, with the content hash of every file before and after |
| `.mode8/snapshots/` | Every file version the journal refers to, so any edit can be undone |
| `.mode8/candidates/` | Generation candidates the Studio keeps until you choose one. Not committed (`.mode8/.gitignore`) |

Commit everything else, `.mode8/` included: the journal and its snapshots are what lets you, a teammate or an agent undo an edit later.

## The sidecar

`master.m8.json` sits next to every master and records where the asset came from: its art type, archetype and facing, its palette and size, the prompt, seed and preset if it was generated, the latest check results, a hash of the master, and its frames with the timing of each animation. Commands read it so you do not repeat yourself: `mode8 export --animations assets/hero/master.m8.json` takes the timing from it, and the Studio shows it. Here is the start of the starter hero's:

```bash
$ head -12 assets/hero/master.m8.json
{
  "archetype": "topdown_hero",
  "art_type": "topdown",
  "created_at": "2026-11-29T22:32:52.132Z",
  "draft": "draft.png",
  "frames": {
    "animations": {
      "attack": {
        "fps": 10,
        "frames": [
          "windup",
          "attack"
```

Mode 8 writes the sidecar for you; you rarely need to open it. [Project format](../reference/project-format.md) documents every key.

## Bring art into a project

Art you made elsewhere (a sheet, a folder of frames, an `.aseprite` file) becomes an asset with `mode8 import`, which writes the master, the frames, the sidecar and, if needed, a palette extracted from the art. See [Bring in your art](../make/importing.md).

## The format version

`version = 1` in `mode8.toml` is the format the project was written in. A Mode 8 that is older than the project refuses to touch it, with a `ProjectVersionError` (exit `3`), rather than damage files it does not understand: update Mode 8 when you see one. Never lower the number by hand. [Stability and versioning](../reference/stability-and-versioning.md) says what a release may change.

## Next

- [Co-editing](../agents/co-editing.md): how the journal lets a person and an agent edit the same asset safely.
- [The Studio](../make/studio.md): the editor that works on projects.
- [Project format](../reference/project-format.md): every file and key, exactly.
