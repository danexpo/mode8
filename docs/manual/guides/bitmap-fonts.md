---
title: Bitmap Fonts
summary: Export Mode 8's built-in 5x7 pixel font as an AngelCode BMFont (.fnt + PNG atlas + JSON metrics) with your own color, outline, shadow and scale, and load it in Godot, PixiJS or LÖVE.
order: 100
---

# Bitmap Fonts

A pixel-art game looks wrong with smooth vector text. `mode8 font` exports Mode 8's own 5x7 pixel font, the one its contact sheets are labeled with, as a standard AngelCode **BMFont**: a `.fnt` description plus a PNG atlas. Most 2D engines load that format directly. You choose the color, an optional outline and drop shadow, and an integer scale. The output is byte-for-byte identical every time you run it.

## Export the font

```bash
$ mode8 font --out-dir exports/font
{"ok": true, "name": "font", "out_dir": "exports/font", "files": ["exports/font/font.png", "exports/font/font.fnt", "exports/font/font_font.json"], "png": "exports/font/font.png", "fnt": "exports/font/font.fnt", "json": "exports/font/font_font.json", "glyph_count": 95, "atlas_size": [97, 49], "scale": 1, "line_height": 9}
```

You get all 95 printable ASCII characters, from space to `~`. Every [starter template](../getting-started/starter-templates.md) also exports this default font into its `exports/font/` folder.

## Style it

White text with a black outline, doubled in size:

```bash
$ mode8 font --out-dir exports/font --name pixel --color '#f8f8f8' --outline '#000000' --scale 2
{"ok": true, "name": "pixel", "out_dir": "exports/font", "files": ["exports/font/pixel.png", "exports/font/pixel.fnt", "exports/font/pixel_font.json"], "png": "exports/font/pixel.png", "fnt": "exports/font/pixel.fnt", "json": "exports/font/pixel_font.json", "glyph_count": 95, "atlas_size": [241, 115], "scale": 2, "line_height": 18}
```

![The pixel font atlas: white glyphs with a black outline at scale 2, shown at 2x on a dark background](../images/bitmap-fonts/pixel-font-atlas.png)

Gold title lettering with a dark drop shadow, tripled, and no JSON:

```bash
$ mode8 font --out-dir exports/font --name title --color '#fcd34d' --shadow '#7c2d12' --scale 3 --formats png,fnt
{"ok": true, "name": "title", "out_dir": "exports/font", "files": ["exports/font/title.png", "exports/font/title.fnt"], "png": "exports/font/title.png", "fnt": "exports/font/title.fnt", "json": null, "glyph_count": 95, "atlas_size": [305, 151], "scale": 3, "line_height": 27}
```

![The title font atlas: gold glyphs with a dark red drop shadow at scale 3](../images/bitmap-fonts/shadow-font-atlas.png)

| Flag | Default | What it does |
|---|---|---|
| `--name` | `font` | Base file name, and the font's face name inside the `.fnt` |
| `--color` | `#ffffff` | Glyph color, as `#rrggbb` |
| `--outline` | none | A 1px outline color (1px times the scale) |
| `--shadow` | none | A drop-shadow color |
| `--scale` | 1 | Whole-number scale from 1 to 16; glyphs and effects grow together |
| `--formats` | `png,fnt,json` | Which files to write |

Bad values are refused before anything is written:

```bash
$ mode8 font --out-dir exports/font --scale 20
{"ok": false, "error": {"type": "InputError", "msg": "scale must be an integer in 1..16, got 20", "param": "scale"}}
$ mode8 font --out-dir exports/font --color red
{"ok": false, "error": {"type": "InputError", "msg": "color must be a '#rrggbb' hex string or an (r, g, b) tuple, got 'red'", "param": "color"}}
```

## The three files

| File | What it is |
|---|---|
| `<name>.png` | The glyph atlas |
| `<name>.fnt` | The AngelCode BMFont text description: one `char` line per glyph with its rectangle, offsets and advance |
| `<name>_font.json` | The same metrics as JSON (`format: "mode8-bitmap-font"`), plus glyph and cell size, `advance`, `line_height`, `base` and the colors used |

The font is monospaced: every character advances by the same amount, listed as `advance` in the JSON. That is 6 pixels for the plain font at scale 1; an outline or shadow and a bigger scale widen it (the outlined `pixel` font above advances 16).

## Load it in an engine

Copy the `.fnt` and its PNG together; the `.fnt` refers to the PNG by file name.

Godot 4 imports `.fnt` files as a `FontFile`:

```gdscript
$Label.add_theme_font_override("font", load("res://assets/font/pixel.fnt"))
```

PixiJS v8 loads it as a bitmap font whose family is the `--name`:

```js
import { Assets, BitmapText } from "pixi.js";
await Assets.load("pixel.fnt");
const label = new BitmapText({ text: "PRESS START", style: { fontFamily: "pixel" } });
```

LÖVE:

```lua
local font = love.graphics.newFont("pixel.fnt")
love.graphics.setFont(font)
```

> [!TIP]
> Keep the engine from smoothing the atlas: use a *Nearest* texture filter in Godot, `TextureStyle.defaultOptions.scaleMode = "nearest"` in PixiJS, and `font:setFilter("nearest", "nearest")` in LÖVE.

## See also

- [UI Kits](ui-kits.md): frames to put the text in
- [Exporting to Game Engines](exporting-to-engines.md)
- [Engine Formats](../reference/engine-formats.md)
- [CLI Reference](../reference/cli.md)
