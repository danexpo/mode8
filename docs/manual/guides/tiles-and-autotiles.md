---
title: Tiles and Autotiles
summary: Make deterministic palette-locked tiles, props and pickups with mode8 tile, and turn one seamless tile into a 16- or 47-tile blob autotile set with a Godot TileSet and a Tiled tileset.
order: 50
---

# Tiles and Autotiles

Diffusion models struggle with tiny art. An 8x8 brick or a 12-pixel potion comes out as mush. So Mode 8 doesn't diffuse them: `mode8 tile` *draws* 29 kinds of tiles, props, weapons and pickups procedurally, straight onto your palette. Then `mode8 autotile` turns any seamless tile into a complete set of terrain edges and corners, ready for the terrain tools in Godot 4 and Tiled. Both commands run on the CPU and give byte-identical output every time.

## Draw a tile

Name a kind, a palette and an output PNG:

```bash
$ mode8 tile brick --palette nes_cobalt_brick --out tiles/brick.png
{"ok": true, "out": "tiles/brick.png", "files": ["tiles/brick.png"], "kind": "brick", "size": [16, 16], "animated": false, "frames": 1}
```

Here is a selection of kinds, each drawn on a bundled palette and shown at 4x:

![Mode 8 tiles at 4x: brick, grass, dirt, water, cobble, scifi_panel, iso_tile, tree, chest, crate, torch, sword, potion, gem, coin, heart and a hud_portrait](../images/tiles-and-autotiles/tile-gallery.png)

| Group | Kinds |
|---|---|
| Terrain and structures | `brick`, `platform`, `stair_up`, `stair_down`, `gate`, `grass`, `dirt`, `water`, `cobble`, `scifi_panel`, `iso_tile` |
| Props | `sconce`, `torch`, `signpost`, `crate`, `chest`, `tree` |
| Weapons and pickups | `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `coin`, `energy_cell` |
| HUD | `hud_portrait` |

Every kind fits the look of whichever palette you pass, so the same `chest` works in a gothic platformer and a pastel farming game. Without `--palette` a kind uses its own built-in colors.

### Animated kinds

`sconce`, `torch` and `water` come with a second frame. Both are listed under `files`, the second one with a `_2` suffix:

```bash
$ mode8 tile water --palette snes_16bit_overworld --out tiles/water.png
{"ok": true, "out": "tiles/water.png", "files": ["tiles/water.png", "tiles/water_2.png"], "kind": "water", "size": [16, 16], "animated": true, "frames": 2}
```

### Sizes

`brick` and `hud_portrait` are drawn directly at whatever `--size` you ask for. Every other kind is drawn at its native size and then scaled with nearest-neighbor, so stick to whole multiples (16x16 to 32x32, say) to keep every pixel square:

```bash
$ mode8 tile grass --palette snes_16bit_overworld --size 32x32 --out tiles/grass_32.png
{"ok": true, "out": "tiles/grass_32.png", "files": ["tiles/grass_32.png"], "kind": "grass", "size": [32, 32], "animated": false, "frames": 1}
```

### HUD portraits

`hud_portrait` crops a little face icon out of a character sprite (the last tile in the picture above), so it needs `--source`:

```bash
$ mode8 tile hud_portrait --out tiles/hud.png
{"ok": false, "error": {"type": "InputError", "msg": "hud_portrait requires a source sprite (--source master.png)", "param": "source"}}
$ mode8 tile hud_portrait --source ../my-game/assets/hero/master.png --palette nes_master_gothic --out tiles/hud.png
{"ok": true, "out": "tiles/hud.png", "files": ["tiles/hud.png"], "kind": "hud_portrait", "size": [14, 14], "animated": false, "frames": 1}
```

## Build an autotile set

A tilemap terrain needs a tile for every way a cell can touch its neighbors: open edges get an outline and a bevel, inner corners get an accent. `mode8 autotile` builds that whole set from one seamless base tile. The base can be a tile kind:

```bash
$ mode8 autotile brick --palette nes_cobalt_brick --out-dir terrain
{"ok": true, "name": "terrain", "source": "brick", "source_type": "kind", "out_dir": "terrain", "layout": "blob16", "formats": ["godot", "tiled"], "tile_size": [16, 16], "tile_count": 16, "sheet": {"image": "terrain/terrain_autotile.png", "json": "terrain/terrain_autotile.json", "size": [64, 64], "columns": 4, "rows": 4}, ..., "godot": {"tres": "terrain/terrain.tres", "atlas_res_path": "res://assets/terrain_autotile.png"}, "tiled": {"tsx": "terrain/terrain.tsx", "image": "terrain_autotile.png"}, "seam_lint": {"size": [16, 16], "pass": true, ...}, ..., "pass": true, ...}
```

![The blob16 brick autotile sheet at 4x: 16 tiles covering every combination of open north, east, south and west edges](../images/tiles-and-autotiles/brick-blob16.png)

Or any PNG of your own, such as a grass tile, here with the 47-tile layout:

```bash
$ mode8 autotile tiles/grass.png --name grass --palette snes_16bit_overworld --layout blob47 --out-dir terrain47
{"ok": true, "name": "grass", "source": "tiles/grass.png", "source_type": "file", "out_dir": "terrain47", "layout": "blob47", "formats": ["godot", "tiled"], "tile_size": [16, 16], "tile_count": 47, "sheet": {"image": "terrain47/grass_autotile.png", "json": "terrain47/grass_autotile.json", "size": [128, 96], "columns": 8, "rows": 6}, ..., "pass": true, ...}
```

![The blob47 grass autotile sheet at 4x: 47 tiles on an 8 by 6 grid, with outlined edges, bevels and inner-corner accents](../images/tiles-and-autotiles/grass-blob47.png)

### Which layout?

| `--layout` | Tiles | Sheet | Handles |
|---|---|---|---|
| `blob16` (default) | 16 | 4x4 | The four sides (N, E, S, W). Simple and fine for blocky terrain. |
| `blob47` | 47 | 8x6, last cell empty | Sides and corners, so inner corners look right. The classic full blob set. |

`--border-px` (default 2) sets the width of the bevel inside the 1px outline.

### What gets written

| File | What it is |
|---|---|
| `<name>_base.png` | The base tile the set was built from |
| `<name>_autotile.png` | The tile sheet |
| `<name>_autotile.json` | The bitmask map: for every neighbor mask, which tile to use and where it is on the sheet. It carries `format_version` and `mode8_version`, like the UI-kit and font manifests. |
| `<name>.tres` | A Godot 4 `TileSet` with terrain peering bits filled in (format `godot`) |
| `<name>.tsx` | A Tiled tileset with a Wang set (format `tiled`) |

`--name` defaults to `terrain`. `--formats godot,tiled` is the default; pass just one to skip the other. The Godot `TileSet` points at its texture by `res://` path, built from `--godot-res-prefix` (default `res://assets`), so either copy the files into that folder of your Godot project or set the prefix to where they will live, for example `--godot-res-prefix res://tilesets`.

### Seam check

Before building, `mode8 autotile` checks that the base tile actually repeats without a visible seam, left-to-right and top-to-bottom. The result is under `seam_lint` in the report. A base tile that fails still gets its sheet written, but `pass` is `false`, `seam_lint.errors` says which edge is the problem, and the command exits `1`:

```bash
$ mode8 autotile seamy.png --name seamy --palette snes_16bit_overworld --out-dir seamy --formats godot
{"ok": true, "name": "seamy", ..., "seam_lint": {"size": [16, 16], "pass": false, "errors": [{"rule": "seam_horizontal", "msg": "left<->right seam contrast 105.3 exceeds 45.0 and is 15.0x the interior mean 7.0 (limit 3.0x): tile does not repeat seamlessly"}], ...}, ..., "pass": false, ...}
```

Fix its edges (Studio's tiled canvas preview makes that easy, see [Studio](studio.md)) and run it again.

## Seamless textures from a prompt

Want a painterly texture instead of a procedural one? With a ComfyUI backend, `mode8 gen --art-type tile` renders a texture that wraps on both axes (see [Generating Sprites](generating-sprites.md)). Feed the result to `mode8 autotile` like any other PNG.

## See also

- [Palettes](../concepts/palettes.md) and the [bundled palette list](../reference/bundled-palettes.md)
- [Godot 4 Scenes](godot.md) for the rest of the Godot workflow
- [Exporting to Game Engines](exporting-to-engines.md) for sprite atlases
- [Starter Templates](../getting-started/starter-templates.md): projects full of ready-made tiles
- [CLI Reference](../reference/cli.md)
