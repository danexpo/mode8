---
title: Palette Swaps
summary: Make color variants of finished sprites with mode8 recolor, ramp to ramp or with an exact color map, and export a Godot 4 palette-swap shader for runtime variants.
order: 60
---

# Palette Swaps

An ice slime, a fire slime, a golden elite knight: classic games got these by swapping palettes, not by redrawing. `mode8 recolor` does the same. It maps every color of a sprite onto another palette, pixel for pixel, so the variant has exactly the same shape as the original and needs no regeneration. It can also bake several palettes into a small Godot 4 shader, so one sprite sheet switches colors at runtime. Everything runs on the CPU.

![The platformer hero and five palette swaps at 5x: original, nes_bone_knight, nes_ember_beast, cyberpunk_neon, cozy_pastel_rpg and gameboy_dmg](../images/palette-swaps/hero-variants.png)

The examples below run inside the platformer starter project (`mode8 init my-game --template platformer`), whose art uses the `nes_master_gothic` palette.

## Swap onto another palette

Give `mode8 recolor` sprites (PNG files or whole folders), an output folder and a target palette:

```bash
$ mode8 recolor assets/hero/frames --out-dir exports/hero_bone2 --source-palette nes_master_gothic --target-palette nes_bone_knight
{"ok": true, "out_dir": "exports/hero_bone2", "files": ["exports/hero_bone2/attack.png", ..., "exports/hero_bone2/windup.png"], "count": 9, "mode": "auto", "source_palette": ".../nes_master_gothic.gpl", "target_palette": ".../nes_bone_knight.gpl", "name": null, "mapping": {"#887c6c": "#887c6c", ..., "#101834": "#2c304c", ..., "#3cbcfc": "#94a0c0", ..., "#e03028": "#d83c30", ...}, "unmapped_colors": [], "off_palette_pixels": 0}
```

The output files keep their names (`idle.png`, `walk_0.png`, ...), so give every variant its own `--out-dir`. The report's `mapping` shows exactly which color became which, and `off_palette_pixels: 0` confirms that every pixel of the result is on the target palette. The 1px `#000000` outline and transparency are never touched.

### How the automatic mapping works

Both palettes are split into *ramps*: runs of one hue from dark to light (greys form their own ramp). Ramps are paired up, biggest with biggest, and inside a ramp each color keeps its relative position, so a shadow stays a shadow and a highlight stays a highlight.

Without `--source-palette`, the source colors are just the handful the sprite uses, and most of them are lone colors with no ramp around them. Those are mapped by lightness instead: each takes the target color closest to its dark-to-light position, so the sprite's darkest color stays dark and its lightest stays light:

```bash
$ mode8 recolor assets/hero/frames --out-dir exports/hero_bone --target-palette nes_bone_knight
{"ok": true, ..., "mode": "auto", "source_palette": null, ..., "mapping": {"#fcf8e8": "#f4ecd4", "#101834": "#2c304c", "#e03028": "#d83c30", "#3cbcfc": "#c4b89c"}, "unmapped_colors": [], "off_palette_pixels": 0}
```

![Left to right at 5x: the original hero, the swap without --source-palette, and the swap with --source-palette nes_master_gothic](../images/palette-swaps/source-palette-matters.png)

Both swaps keep the shading readable, but they differ. In the middle (lightness only) the bright blue trim became a light bone color. On the right, with the project palette as the source, the blue sits in a blue ramp of `nes_master_gothic`, so it is paired with the bone knight's steel ramp and turns cool grey-blue (`#3cbcfc` to `#94a0c0`).

> [!TIP]
> Pass the palette the art was made with as `--source-palette` when you want hues to follow ramps. In a starter project that is the template palette; in your own project it is the asset's palette from [Projects](../concepts/projects.md).

## Swap exact colors with a color map

When you know exactly what you want, write a JSON map of `#rrggbb` pairs and pass it with `--color-map`. This one turns the red cloak brown and the blue trim gold:

```json
{"#e03028": "#9c4834", "#3cbcfc": "#f8d44c"}
```

```bash
$ mode8 recolor assets/hero/frames/idle.png --out-dir exports/hero_gold --color-map gold.json
{"ok": true, "out_dir": "exports/hero_gold", "files": ["exports/hero_gold/idle.png"], "count": 1, "mode": "explicit", "source_palette": null, "target_palette": null, "name": null, "mapping": {"#e03028": "#9c4834", "#3cbcfc": "#f8d44c"}, "unmapped_colors": ["#101834", "#fcf8e8"], "off_palette_pixels": null}
```

![The hero before and after the explicit color map, at 5x](../images/palette-swaps/color-map.png)

A color map takes priority over the automatic mapping. Colors it doesn't mention stay as they are and are listed under `unmapped_colors`. `off_palette_pixels` is `null` here because no target palette was given to check against. A malformed JSON file is an `InputError` (exit `2`) that names the file.

## Runtime variants with a Godot 4 shader

Instead of shipping one sprite sheet per variant, ship one sheet plus a palette lookup texture, and let a shader swap the colors in the game. Add `--shader` and name each variant with `--variants name=palette,...`:

```bash
$ mode8 recolor assets/hero/frames --out-dir exports/hero_swap --name hero --shader --source-palette nes_master_gothic --variants bone=nes_bone_knight,ember=nes_ember_beast
{"ok": true, "shader": {"name": "hero", "out_dir": "exports/hero_swap", "shader": "exports/hero_swap/hero_palette_swap.gdshader", "palette_tex": "exports/hero_swap/hero_palettes.png", "material": "exports/hero_swap/hero_palette_swap.tres", "files": [...], "variants": ["bone", "ember"], "variant_index": {"bone": 1, "ember": 2}, "colors": 32, "source_colors": [...], "texture_size": [32, 3], "mappings": {...}}}
```

| File | What it is |
|---|---|
| `hero_palettes.png` | The lookup texture: row 0 holds the source colors, one more row per variant |
| `hero_palette_swap.gdshader` | A `canvas_item` shader that replaces each source color with the same column of the chosen row |
| `hero_palette_swap.tres` | A ready `ShaderMaterial` that wires the two together |

Put the material on your `Sprite2D` or `AnimatedSprite2D` and pick a variant by its index. `0` keeps the original colors; the report's `variant_index` tells you the rest:

```gdscript
var mat: ShaderMaterial = load("res://assets/hero_palette_swap.tres")
$AnimatedSprite2D.material = mat
mat.set_shader_parameter("variant_index", 2)  # ember
```

The lookup texture uses exactly the same color mapping as the recolored PNGs would, so a runtime variant matches its baked counterpart pixel for pixel. Agents get the same export from the `mode8_recolor` MCP tool with `shader`, `variants` and `godot_res_prefix` (see [Agents and MCP](agents-and-mcp.md)).

`--name` sets the base name of these three files (default `sprite`). On the CLI it names only the shader files; the recolored PNGs keep their source file names. The MCP tool's and Python API's `name` also suffix the PNGs (`idle_<name>.png`), and both behaviors are kept as they are for compatibility. The material refers to the shader and texture by `res://` path built from `--godot-res-prefix` (default `res://assets`), so copy the files there or pass the folder they will live in. With `--shader` alone only the shader files are written; add `--target-palette` as well if you also want recolored PNGs. If you leave out `--variants`, the shader gets one variant: the `--target-palette`.

## Common mistakes

Recolor refuses to write over its own inputs, and it needs to know what to do:

```bash
$ mode8 recolor assets/hero/frames --out-dir assets/hero/frames --target-palette nes_bone_knight
{"ok": false, "error": {"type": "InputError", "msg": "refusing to overwrite source sprite(s) .../assets/hero/frames/attack.png, .../assets/hero/frames/hurt.png, ...", "param": "out_dir"}}
$ mode8 recolor assets/hero/frames --out-dir exports/x
{"ok": false, "error": {"type": "InputError", "msg": "mode8 recolor needs --target-palette PALETTE, --color-map MAP.json and/or --shader"}}
```

Both exit `2` and write nothing.

## See also

- [Palettes](../concepts/palettes.md) and the [bundled palette list](../reference/bundled-palettes.md)
- [Visual Effects](vfx.md): hit flashes and dissolves that also stay on the palette
- [Godot 4 Scenes](godot.md): where the rest of the Godot exports go
- [CLI Reference](../reference/cli.md)
