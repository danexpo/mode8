---
title: Palettes
summary: Why every Mode 8 asset is locked to a palette, why pure black is reserved for the outline, and where palettes come from.
order: 30
---

# Palettes

Pixel art lives and dies by its palette. A sprite that uses exactly the colors of its palette looks deliberate, swaps cleanly into another palette, and indexes into an 8-bit PNG. A sprite with 400 almost-identical colors looks like a blurry photo. That is why almost every Mode 8 command takes a `--palette`, and why lint fails on any color that is not in it.

![The same knight_right draft in cozy_pastel_rpg, cyberpunk_neon, gameboy_dmg and nes_crimson_hero](../images/palettes/knight-four-palettes.png)

Clockwise from the top left: `cozy_pastel_rpg`, `cyberpunk_neon`, `nes_crimson_hero`, `gameboy_dmg`. Same pose, same command, a different `--palette` each time:

```bash
$ mode8 draft knight_right --palette gameboy_dmg --out knight_gameboy_dmg.png
{"ok": true, "out": "knight_gameboy_dmg.png", "archetype": "knight_right", "size": [32, 36]}
```

## Locked palettes

An asset is *locked* to one palette. Mode 8 enforces the lock everywhere:

- **Generation** (`gen`, `inpaint`, `pixelize`) keys away the background first, then snaps every pixel to the nearest palette color.
- **Deterministic tools** (`draft`, `tile`, `autotile`, `fx`, `ui`) draw only with palette colors.
- **Lint** reports any off-palette pixel, with coordinates:

```bash
$ mode8 lint knight_gameboy_dmg.png --palette gameboy_dmg
{"ok": true, "file": "knight_gameboy_dmg.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 365, "colors": 4, "components": 1}}

$ mode8 lint knight_gameboy_dmg.png --palette nes_crimson_hero
{"ok": true, "file": "knight_gameboy_dmg.png", "size": [32, 36], "pass": false, "errors": [{"rule": "palette", "msg": "4 off-palette colors (#0f380f, #306230, #8bac0f, #9bbc0f), 365 px: (10,1) (8,2) (9,2) (10,2) (11,2) (12,2) (6,3) (7,3) (8,3) (9,3) ... (+355 more)", "pixels": [[10, 1], [8, 2], ...]}], ...}
```

The second check exits `1`. The lesson: **lint each asset against the palette it was made with.** Running `mode8 verify` over a folder of assets in mixed palettes reports palette errors that are not real problems.

## Black is reserved for the outline

Every bundled palette keeps pure black, `#000000`, *out* of its colors. Black is reserved for the 1px outer outline that `--outline-black` (and the outlined [art types](art-types.md)) add around a sprite. Keeping it out of the interior has two benefits:

- The outline always reads, on light and dark backdrops alike.
- Dark interior details (a cloak, a shadow) never melt into a black night sky, because they are never pure black.

Lint enforces the split. The outer outline may be black even though black is not in the palette (turn that off with `--no-allow-outline-black`). Add `--check-interior-black` to fail on black pixels *inside* the silhouette. Wherever Mode 8 builds a palette for you (the Studio's palette import, `mode8 import` palette extraction), black entries are dropped and reported.

## Where palettes come from

Any `--palette` flag accepts:

| You pass | Mode 8 uses |
|---|---|
| A bundled name, like `nes_crimson_hero` | One of the 16 palettes that ship with Mode 8 |
| A `.gpl` file path | A GIMP palette (one `R G B` triple per line) |
| A `.hex` or `.txt` file path | One `rrggbb` (or `#rrggbb`) color per line |
| A `.png`, `.gif`, `.bmp` or `.webp` path | The unique opaque colors of that image |

A hex file is the quickest way to bring in a palette from elsewhere:

```bash
$ printf "1a1c2c\n5d275d\nb13e53\nef7d57\nffcd75\na7f070\n" > sweetie6.hex
$ mode8 draft knight_right --palette sweetie6.hex --out knight_hex.png
{"ok": true, "out": "knight_hex.png", "archetype": "knight_right", "size": [32, 36]}
```

An unknown name is an `InputError` (exit `2`) that names the parameter and lists every bundled palette:

```bash
$ mode8 draft knight_right --palette nope --out x.png
{"ok": false, "error": {"type": "InputError", "msg": "palette 'nope' not found as a file or bundled palette; available: cozy_pastel_rpg, cutscene_painterly_48, cyberpunk_neon, gameboy_dmg, isometric_terracotta, monochrome_1bit, nes_bone_knight, nes_cobalt_brick, nes_crimson_hero, nes_ember_beast, nes_flame_prop, nes_gilded_boss, nes_master_gothic, nes_midnight_bg, snes_16bit_overworld, vibrant_16", "param": "palette"}}
```

### The bundled palettes

| Genre | Palettes (colors) |
|---|---|
| 16-bit SNES | `snes_16bit_overworld` (32) |
| Cozy pastel | `cozy_pastel_rpg` (24) |
| Cyberpunk neon | `cyberpunk_neon` (24) |
| Handheld | `gameboy_dmg` (4) |
| 1-bit | `monochrome_1bit` (2) |
| General purpose | `vibrant_16` (16) |
| Painterly | `cutscene_painterly_48` (48) |
| Isometric | `isometric_terracotta` (24) |
| Classic NES gothic | `nes_crimson_hero` (10), `nes_cobalt_brick` (8), `nes_ember_beast` (8), `nes_bone_knight` (8), `nes_flame_prop` (8), `nes_gilded_boss` (10), `nes_master_gothic` (32), `nes_midnight_bg` (7) |

Every color of every one, with swatches, is in [bundled palettes](../reference/bundled-palettes.md). Agents can also read them over MCP from the `mode8://palettes` resource.

### Project palettes

A project's `palettes/` folder holds palettes of its own: one a [starter template](../getting-started/starter-templates.md) copied in, one `mode8 import` extracted from imported art, or one you saved in the Studio's palette editor. The Studio, the MCP project tools, `mode8 import --palette` and `default_palette` in `mode8.toml` find these by bare name.

> [!WARNING]
> Other CLI commands do *not* look in `palettes/` by name. `mode8 lint --palette swamp` fails even when `palettes/swamp.gpl` exists. Pass it as a path instead: `--palette palettes/swamp.gpl`.

## Auto-palettes

When no palette fits yet, `mode8 gen --colors N` (and `mode8 pixelize --colors N`) derives `N` colors from the image itself, no `.gpl` needed. It is handy for a first title-screen sketch. Lock the result to a real palette before you build a set of assets that must match.

## Matching colors: metric and dither

Two flags control how a pixel snaps to the palette:

- `--metric oklab` matches perceptually (better for painterly art); `--metric redmean` is the fast classic. [Art types](art-types.md) choose a sensible default.
- `--dither bayer4`, `bayer2` or `checker` adds ordered dithering for smoother gradients; `none` keeps flat color areas.

## Changing palettes later

Never regenerate a sprite just to get a color variant. `mode8 recolor` remaps sprites ramp-to-ramp onto another palette, deterministically and without changing a single pixel's position. It can also write a Godot shader that swaps palettes at runtime. See [palette swaps](../guides/palette-swaps.md).

In the Studio, the Palette panel has a live **Preview** of any palette on the canvas, a **Swap** that remaps the asset, an **Edit** mode with a ramp builder, and **Import** for `.gpl` and `.hex` files. See [the Studio](../guides/studio.md).

## See also

- [Bundled palettes](../reference/bundled-palettes.md)
- [Palette swaps](../guides/palette-swaps.md)
- [Quality checks](../guides/quality-checks.md): ramp harmony and other advisory checks
- [Art types](art-types.md)
