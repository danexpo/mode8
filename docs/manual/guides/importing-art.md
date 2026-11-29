---
title: Importing Art
summary: Bring sprite sheets, strips, folders of frame PNGs and Aseprite files into a Mode 8 project with mode8 import, keeping every pixel and recording the frames, animations and palette.
order: 110
---

# Importing Art

You probably have art already: a sprite sheet from an old project, a folder of frames from another tool, an `.aseprite` file. Never regenerate it. `mode8 import` turns it into a proper Mode 8 project asset (`assets/<name>/` with a master, its frames and an animation map) without changing a single pixel. From there it works with Studio, per-frame overrides, palette swaps, effects and every export format, just like art Mode 8 made itself.

## Import a sprite sheet

Tell Mode 8 the cell size, and any border (`--margin`) or gap between cells (`--spacing`). This sheet has nine 32x36 frames with a 1px border and 1px gaps:

![A 3 by 3 sprite sheet of a knight: 32x36 cells with 1px margin and spacing, windup and attack first, shown at 4x](../images/importing-art/hero-sheet.png)

```bash
$ mode8 import art/knight_sheet.png --project-root game --name knight --cell-size 32x36 --margin 1 --spacing 1 --frame-names windup,attack,hurt,idle,jump,walk_0,walk_1,walk_2,walk_3 --palette nes_master_gothic
{"ok": true, "asset": "knight", "project_root": ".../game", "project_initialized": true, "source_type": "spritesheet", "source": "knight_sheet.png", "palette": "nes_master_gothic", "palette_path": ".../nes_master_gothic.gpl", "palette_created": false, "size": [32, 36], "frame_count": 9, "frames": ["windup", "attack", "hurt", "idle", "jump", "walk_0", "walk_1", "walk_2", "walk_3"], "frames_recorded": true, "animations": {"attack": {"frames": ["windup", "attack"], "fps": 8, "loop": false}, "hurt": {"frames": ["hurt"], "fps": 8, "loop": false}, "idle": {"frames": ["idle"], "fps": 4, "loop": true}, "jump": {"frames": ["jump"], "fps": 8, "loop": false}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}}, "master_frame": "idle", "fps": 8, "master": "assets/knight/master.png", "layers_mode": "flatten", "layers_imported": 0, "warnings": [], "sheet": {"layout": "cell_size", "source_size": [100, 112], "cell_size": [32, 36], "cols": 3, "rows": 3, "margin": 1, "spacing": 1, "total_cells": 9, "kept_frames": 9, "empty_cells": []}}
```

A few things happened here:

- The `game` folder had no `mode8.toml`, so the project was created (`project_initialized: true`). `--project-root` defaults to the current folder.
- Cells are read left to right, top to bottom, and named by `--frame-names` (one name per kept frame). Without it, frames are called `frame_00`, `frame_01`, and so on, and all land in one `frame` animation.
- Animations were inferred from the names: `walk_0`..`walk_3` became `walk`, `windup` + `attack` became `attack`.
- The master is the frame named `idle`, else the first frame. Pick another with `--master-frame`.

### Cutting the grid

| Flag | What it does |
|---|---|
| `--cell-size WxH` | Size of one cell |
| `--cols`, `--rows` | Or give the grid instead of a cell size |
| `--margin` | Pixels of border around the whole sheet (default 0) |
| `--spacing` | Pixels between cells (default 0) |
| `--keep-empty` | Keep fully transparent cells; by default they are skipped and listed under `empty_cells` |

A strip of square frames is detected automatically, so a 64x16 strip of four 16x16 coins needs no grid flags at all (the report says `"layout": "horizontal_strip"`). For a strip of non-square frames, give the cell size:

```bash
$ mode8 import art/slime_strip.png --project-root game --name slime --cell-size 24x20 --frame-names idle,hop_0,hop_1
{"ok": true, "asset": "slime", ..., "source_type": "spritesheet", "source": "slime_strip.png", "palette": "slime", "palette_path": "palettes/slime.gpl", "palette_created": true, "size": [24, 20], "frame_count": 3, "frames": ["idle", "hop_0", "hop_1"], ..., "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "hop": {"frames": ["hop_0", "hop_1"], "fps": 8, "loop": true}}, ..., "sheet": {"layout": "cell_size", "source_size": [72, 20], "cell_size": [24, 20], "cols": 3, "rows": 1, ...}}
```

## Import a folder of frames

Point `import` at a folder of PNGs. Files are sorted naturally (`walk_2` before `walk_10`), and one leading `<name>_` is stripped from each file name, so `hero_walk_0.png` imported with `--name hero` becomes the frame `walk_0`:

```bash
$ mode8 import art/hero_frames --project-root game --name hero --palette nes_master_gothic
{"ok": true, "asset": "hero", ..., "source_type": "png_dir", "source": "hero_frames", "palette": "nes_master_gothic", ..., "frames": ["attack", "hurt", "idle", "jump", "walk_0", "walk_1", "walk_2", "walk_3", "windup"], ..., "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}, "jump": {"frames": ["jump"], "fps": 8, "loop": false}, "attack": {"frames": ["windup", "attack"], "fps": 10, "loop": false}, "hurt": {"frames": ["hurt"], "fps": 8, "loop": false}}, "master_frame": "idle", "fps": 8, ..., "source_info": {"files": ["hero_attack.png", "hero_hurt.png", "hero_idle.png", ...], "skipped": []}}
```

This folder holds frames made by `mode8 anim` (see [Animation](animation.md)), so it also contains the `hero.anim.json` timing sidecar. `import` reads it: the attack keeps its 10 fps instead of falling back to `--fps`. Frames the sidecar doesn't cover are still grouped by name.

## Import an Aseprite file

`.ase` and `.aseprite` files are read directly, no Aseprite install needed. Frames are composited, tags become animations, and each tag's fps comes from its frame durations:

```bash
$ mode8 import art/hero.aseprite --project-root game --name hero_ase
{"ok": true, "asset": "hero_ase", ..., "source_type": "aseprite", "source": "hero.aseprite", "palette": "hero_ase", "palette_path": "palettes/hero_ase.gpl", "palette_created": true, "size": [32, 36], "frame_count": 9, "frames": ["attack_0", "attack_1", "hurt", "idle", "jump", "walk_0", "walk_1", "walk_2", "walk_3"], ..., "animations": {"attack": {"frames": ["attack_0", "attack_1"], "fps": 8, "loop": false}, ...}, ..., "source_info": {"size": [32, 36], "color_depth": 32, "layers": ["sprite"], "tags": ["attack", "hurt", "idle", "jump", "walk"], "durations_ms": [125, 125, 125, 250, 125, 125, 125, 125, 125], "warnings": []}}
```

Aseprite files don't store frame names, so frames are named after their tag: a one-frame tag keeps the tag name (`idle`), a longer tag is numbered (`attack_0`, `attack_1`). `--fps` only applies to PNG sources. To keep the file's layers as a Mode 8 layer stack instead of flattening them, add `--layers keep`; see [Aseprite](aseprite.md).

## The palette

- With `--palette`, the asset is locked to an existing bundled or project palette (`palette_created: false`).
- Without it, Mode 8 extracts the colors of the imported pixels into `palettes/<name>.gpl` and locks the asset to that (`palette_created: true`). Pure black is left out of the extracted palette because it is reserved for the 1px outline, but black pixels in the art itself are untouched.

Pass `--art-type` to record what kind of art it is (see [Art Types](../concepts/art-types.md)).

## When an import fails

```bash
$ mode8 import art/missing.png --project-root game --name nope
{"ok": false, "error": {"type": "NotFoundError", "msg": "source not found: art/missing.png", "path": "art/missing.png"}}
$ mode8 import art/knight_sheet.png --project-root game --name knight
{"ok": false, "error": {"type": "AssetExistsError", "msg": "asset already exists: knight", "asset": "knight", "path": "assets/knight"}}
```

Both are bad input, exit `2`, and nothing is written. `AssetExistsError` means the name is taken: the existing asset is left alone, so pick a new `--name` or delete the old asset first. At most 256 frames, and 4096 sheet cells, are read per import.

## See also

- [Projects](../concepts/projects.md): what an asset folder contains
- [Aseprite](aseprite.md): round-trip `.aseprite` files and layer stacks
- [Studio](studio.md): edit the imported asset
- [Exporting to Game Engines](exporting-to-engines.md)
