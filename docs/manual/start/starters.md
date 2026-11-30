---
title: Starters
summary: Four ready-to-run genre projects (platformer, top-down, isometric, sci-fi), each with its art, a UI kit, a font and a Godot 4 level.
order: 30
---

# Starters

A starter is a whole small game project in one command: a hero with its animations, an enemy, the terrain, props, a UI kit and a font, all in one palette, plus a Godot 4 project with a level that runs. Use one to learn Mode 8, as the base of a game jam entry, or as a reference for how the pieces fit together. A starter needs no GPU and takes a few seconds.

```bash
$ mode8 list templates
4 starter templates
  platformer  Side-scrolling platformer · 19 assets · nes_master_gothic
  topdown     3/4 top-down adventure · 16 assets · snes_16bit_overworld
  isometric   2:1 isometric village square on 40x20 tiles · 14 assets · isometric_terracotta
  scifi       Side-view sci-fi · 16 assets · cyberpunk_neon

Next:
  mode8 init my-game --template platformer
```

| Starter | Genre | Palette | UI style | Grid |
|---|---|---|---|---|
| `platformer` | Side-scrolling platformer: a knight in a castle courtyard with stairs, a one-way ledge, torches, a slime, a chest and coins | `nes_master_gothic` | `bevel` | 32x32 tiles |
| `topdown` | 3/4 top-down adventure: a hero on a dirt path through a meadow with a pond, trees, a signpost, a chest and a slime | `snes_16bit_overworld` | `rounded` | 32x32 tiles |
| `isometric` | 2:1 isometric village square: a house and a tower on the grid, trees, a chest and the hero | `isometric_terracotta` | `flat` | 40x20 tiles |
| `scifi` | Side-view sci-fi: a mech on hull-panel decks in a station corridor, a blob, energy cells on a metal ledge and a bulkhead door | `cyberpunk_neon` | `scifi` | 32x32 tiles |

![The four starters as Godot 4 runs them: platformer, top-down, isometric and sci-fi](../images/start/starters-all.png "The four starters, as Godot 4 runs them")

## Make one

Name a folder and a starter:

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

Then open `town/godot` in Godot 4.3 or newer and press <kbd>F5</kbd>:

```bash norun=editor
godot -e --path town/godot
```

The side-view starters (`platformer`, `scifi`) walk with the arrows or <kbd>A</kbd>/<kbd>D</kbd>, jump with <kbd>Space</kbd> and attack with <kbd>J</kbd>. The `topdown` and `isometric` heroes walk with the arrows or <kbd>W</kbd><kbd>A</kbd><kbd>S</kbd><kbd>D</kbd> and attack with <kbd>J</kbd>. Every starter renders at 480x270 and scales the window by whole numbers, so pixels stay square.

## What is inside

Every starter has the same layout. Its own `README.md` lists its assets and the commands that rebuild them.

| Part | Where | What it is |
|---|---|---|
| Project | `mode8.toml`, `palettes/` | A Mode 8 project set to the starter's palette, so every command you run inside it uses that palette |
| Hero | `assets/hero/` | The master, its `draft.png`, and the animation frames with their timing |
| Enemy and props | `assets/<name>/` | One asset each: the slime or blob, the chest, coins, crates and the rest |
| Terrain | `assets/<name>/` and `godot/art/tiles/` | The tiles, and a Godot TileSet with collision built from them |
| UI kit and font | `assets/ui_*/`, `godot/art/ui/`, `godot/art/font/` | 9-slice dialog box, panel, button, slot frame and health bar, a Godot theme, and the pixel font |
| Godot project | `godot/` | `main.tscn` (the level), `player.gd` (the hero controller) and `art/` (everything exported) |
| Picture | `preview.png` | The level, drawn by Mode 8 itself |

The art is the same on every machine: run the command twice and you get the same pixels. Every asset is checked against the palette when the starter is made, and the summary says how many passed.

## Make it yours

A starter is an ordinary project, so everything in this manual works on it. The usual next steps:

- **Paint** on any asset in the Studio with `mode8 studio town`; see [The Studio](../make/studio.md).
- **Animate** an edited hero again with `mode8 anim`, and **export** it back into `godot/art/` with the command the `init` summary printed; see [Animation](../make/animation.md) and [Godot](../ship/godot.md).
- **Generate** a new hero from the starter's own draft once the local AI is set up; see [Your first character](first-character.md).
- **Change the palette** of everything at once with a palette swap; see [Palettes](../make/palettes.md#palette-swaps).

## Run it again

`mode8 init` never overwrites your work. Running it again on the same folder keeps every asset that is already there and only adds what is missing, such as an asset you deleted:

```bash
$ mode8 init town --template topdown
✓ Created the topdown starter in town/
  0 assets · palette snes_16bit_overworld
  UI kit → town/godot/art/ui/ · font → town/godot/art/font/
  Godot project → town/godot/ (runs main.tscn)
  kept 16 existing files (--force overwrites)

Next:
  cd town
  godot -e --path godot
  mode8 studio .
  mode8 export assets/hero/frames --out-dir godot/art/hero --name hero --formats godot,godot_scene --animations assets/hero/master.m8.json
```

Add `--force` to put the starter's original art back over your changes.

## From an agent

The MCP tool `mode8_project_init` makes a starter too: pass `project_root` and `template`. Each asset it writes is recorded in the project's history, so the agent and you can undo it like any other edit. See [MCP server](../agents/mcp.md).

## Next

- [Quickstart](quickstart.md): a guided tour of the platformer starter.
- [Projects](projects.md): every file in a project.
- [Your first character](first-character.md): replace the starter hero with one you generate.
