---
title: Aseprite
summary: Round-trip art between Mode 8 and Aseprite - export frames or a layer stack as .aseprite files with tags and timing, read .aseprite files back into PNGs or project assets, and keep their layers.
order: 120
---

# Aseprite

Aseprite is where many pixel artists live, so Mode 8 reads and writes `.aseprite` files natively, in pure Python, with no Aseprite install needed. Export frames with their animation tags and timing, open them in Aseprite to polish by hand, and bring them back. A project asset's layer stack travels both ways as real Aseprite layers.

The examples run inside the platformer starter project (`mode8 init my-game --template platformer`).

## Export frames to an .aseprite file

```bash
$ mode8 aseprite export assets/hero/frames --out exports/hero.aseprite --palette nes_master_gothic
{"ok": true, "out": "exports/hero.aseprite", "size": [32, 36], "color_depth": 32, "frame_count": 9, "frames": ["windup", "attack", "hurt", "idle", "jump", "walk_0", "walk_1", "walk_2", "walk_3"], "durations_ms": [125, 125, 125, 250, 125, 125, 125, 125, 125], "layers": ["sprite"], ..., "palette_size": 33, "transparent_index": null, "palette_snapped_pixels": 0, "tags": [{"name": "attack", "from": 0, "to": 1, "fps": 8, "loop": false}, {"name": "hurt", "from": 2, "to": 2, "fps": 8, "loop": false}, {"name": "idle", "from": 3, "to": 3, "fps": 4, "loop": true}, {"name": "jump", "from": 4, "to": 4, "fps": 8, "loop": false}, {"name": "walk", "from": 5, "to": 8, "fps": 8, "loop": true}], "bytes": 3307}
```

Frames are grouped into animations from their names and reordered so each animation is one contiguous Aseprite **tag** (that's why `windup` comes first: it opens the `attack` tag). Each frame's duration comes from its animation's fps, and `--fps` (default 8) sets the base rate. `--palette` is written as the document palette (plus pure black when the art uses it for the outline, hence `palette_size: 33`), which makes Aseprite's color bar match your project.

### 32-bit or indexed

`--color-depth 32` (the default) writes an RGBA document. `--color-depth 8` writes an Indexed one, with index 0 as the transparent entry:

```bash
$ mode8 aseprite export assets/hero/frames --out exports/hero8.aseprite --color-depth 8
{"ok": true, "out": "exports/hero8.aseprite", "size": [32, 36], "color_depth": 8, ..., "palette_size": 6, "transparent_index": 0, "palette_snapped_pixels": 0, ...}
```

Without `--palette`, the color table is built from the frames' own colors, so nothing changes (`palette_snapped_pixels: 0`). With a palette, the palette becomes the color table. Pure black is kept as an extra entry when the art uses it for the outline, even though the bundled palettes leave `#000000` out on purpose, so the outline survives:

```bash
$ mode8 aseprite export assets/hero/frames --out exports/hero8p.aseprite --color-depth 8 --palette nes_master_gothic
{"ok": true, "out": "exports/hero8p.aseprite", "size": [32, 36], "color_depth": 8, ..., "palette_size": 34, "transparent_index": 0, "palette_snapped_pixels": 0, ...}
```

That is the transparent entry, the 32 palette colors and black. Watch `palette_snapped_pixels`: anything above 0 means some pixels were not on the palette and were moved to the nearest entry.

## Read an .aseprite file into PNGs

```bash
$ mode8 aseprite import exports/hero.aseprite --out-dir scratch/from_ase --prefix hero
{"ok": true, "source": "exports/hero.aseprite", "out_dir": "scratch/from_ase", "size": [32, 36], "color_depth": 32, "frame_count": 9, "durations_ms": [...], "layers": ["sprite"], "palette_size": 33, "tags": [...], "animations": {"attack": {"frames": ["attack_0", "attack_1"], "fps": 8, "loop": false, "direction": "forward"}, ..., "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true, "direction": "forward"}}, "untagged_frames": [], "files": ["scratch/from_ase/hero_attack_0.png", "scratch/from_ase/hero_attack_1.png", "scratch/from_ase/hero_hurt.png", ...], "warnings": []}
```

Every frame is composited from its visible layers and written as a PNG. Aseprite stores no frame names, so frames are named after their tag: a one-frame tag keeps the tag's name (`hurt`), a longer tag is numbered (`attack_0`, `attack_1`). After a round trip, the frames formerly called `windup` and `attack` are `attack_0` and `attack_1`, so rename them if your engine expects the original names.

To bring a file straight into a project as an asset, with its palette and animations recorded, use `mode8 import` instead (see [Importing Art](importing-art.md)).

## Layer stacks, both ways

A project asset can hold a stack of layers (see [Layers and History](../concepts/layers-and-history.md)). Add a layer from a PNG of exactly the asset's canvas size:

```bash
$ mode8 layers add --project-root . --asset hero --image-path art/scar.png --name Scar
{"ok": true, "action": "add", "asset": "hero", "sha256": "72c70438...", "previous_sha256": "a6afc5aa...", "entry_id": "20261129T132325205839-333cde05", "layers": [{"id": "base", "name": "Base", "file": "base.png", "visible": true, "opacity": 255, "sha256": "a6afc5aa..."}, {"id": "layer-1", "name": "Scar", "file": "layer-1.png", "visible": true, "opacity": 255, "sha256": "d4b315ea..."}], "layer_id": "layer-1", "index": 1}
```

![Left to right at 6x: the hero's Base layer, the Scar layer on its own, and the flattened master](../images/aseprite/layer-stack.png)

Export the stack with real Aseprite layers, names, visibility and opacity:

```bash
$ mode8 aseprite export --project-root . --asset hero --layered --out exports/hero_layers.aseprite
{"ok": true, "out": "exports/hero_layers.aseprite", "size": [32, 36], "color_depth": 32, "frame_count": 1, "frames": ["frame_00"], ..., "layers": ["Base", "Scar"], ..., "layer_ids": ["base", "layer-1"], "project_root": ".../my-game", "asset": "hero", "layered": true, "layer_count": 2, "layers_exported": true}
```

And import an `.aseprite` file with its layers kept as the new asset's stack, instead of flattened:

```bash
$ mode8 import exports/hero_layers.aseprite --project-root . --name hero_scarred --layers keep
{"ok": true, "asset": "hero_scarred", ..., "master_frame": "frame_00", ..., "layers_mode": "keep", "layers_imported": 2, "warnings": [], "layers": [{"id": "Base", "name": "Base", "visible": true, "opacity": 255, "file": "Base.png"}, {"id": "Scar", "name": "Scar", "visible": true, "opacity": 255, "file": "Scar.png"}], ...}
```

`--layers keep` takes the layers of the master frame. The asset's `master.png` is always the flattened stack, so lint, animation and export keep working unchanged.

### Things to know

`aseprite export --project-root . --asset NAME` without `--layered` writes the asset's flat **master** as a one-frame file, not its animation frames. To export the animation, pass the frames folder (`assets/hero/frames`) as in the first example.

`--layered` needs an asset that has a layer stack:

```bash
$ mode8 aseprite export --project-root . --asset slime --layered --out exports/x.aseprite
{"ok": false, "error": {"type": "NotFoundError", "msg": "asset 'slime' has no layers; drop --layered to export its flat master", "asset": "slime"}}
```

Studio's Export pane has an `Aseprite` checkbox that writes the same files, plus `<name>_layers.aseprite` for layered assets. See [Studio](studio.md).

## See also

- [Importing Art](importing-art.md): `.aseprite` files as project assets
- [Layers and History](../concepts/layers-and-history.md): how layer stacks and undo work
- [Exporting to Game Engines](exporting-to-engines.md)
- [CLI Reference](../reference/cli.md)
