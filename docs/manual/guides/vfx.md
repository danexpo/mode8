---
title: Visual Effects
summary: Generate deterministic, palette-locked VFX frames with mode8 fx, from hit flashes and dissolves made from your sprite to standalone explosions, sparkles and slashes.
order: 70
---

# Visual Effects

Games need dozens of little effects: the white flash when an enemy is hit, a dissolve when it dies, a puff of smoke, a sword arc. Re-diffusing a sprite for each of those would change its pixels. `mode8 fx` draws them deterministically instead. Effects made from a sprite reuse that sprite's exact pixels and colors, and standalone effects are drawn from scratch on your palette. The output is ordinary frame PNGs with crisp, fully opaque-or-transparent pixels, so they lint, export and animate like any other frames.

The examples below run inside the platformer starter project (`mode8 init my-game --template platformer`).

## Effects made from your sprite

Six kinds start from a master sprite passed with `--source`:

```bash
$ mode8 fx --kinds hitflash,dissolve,spawn,shatter,afterimage,outline_pulse --source assets/hero/master.png --palette nes_master_gothic --out-dir fx/hero --prefix hero --sheet shots/hero_fx.png
{"ok": true, "kinds": ["hitflash", "dissolve", "spawn", "shatter", "afterimage", "outline_pulse"], "out_dir": "fx/hero", "source": "assets/hero/master.png", "palette": ".../nes_master_gothic.gpl", "seed": 0, "frame_count": 6, "files": ["fx/hero/hero_hitflash_00.png", ..., "fx/hero/hero_outline_pulse_05.png"], "frame_names": ["hitflash_00", ...], "animations": {"hitflash": {"frames": ["hitflash_00", ..., "hitflash_05"], "fps": 12, "loop": false}, ...}, "effects": {"hitflash": {"size": [32, 36], "frames": 6, "colors_used": [...], "sprite_derived": true}, ...}, "sheet": "shots/hero_fx.png"}
```

![Contact sheet of the six sprite-derived effects on the knight: hitflash, dissolve, spawn, shatter, afterimage and outline_pulse, six frames each](../images/vfx/hero-fx-sheet.png)

| Kind | What it does | Loops |
|---|---|---|
| `hitflash` | Flashes the silhouette to a light color and back | no |
| `dissolve` | Breaks the sprite up into a sparse pixel pattern until it is gone | no |
| `spawn` | The dissolve in reverse: the sprite assembles from scattered pixels | no |
| `shatter` | Bursts the sprite into fragments that fly apart | no |
| `afterimage` | Adds a trailing ghost outline, for dashes and speed | yes |
| `outline_pulse` | Pulses a glowing outline around the silhouette | yes |

These effects use only the source sprite's colors, plus the `--palette` colors when you pass one. The canvas is the source sprite's size.

## Standalone effects

Five kinds need no sprite. They are drawn on a `--size WxH` canvas and mapped onto the palette, with a 1px outline:

```bash
$ mode8 fx --kinds impact,slash_arc,explosion,smoke_puff,sparkle --palette nes_flame_prop --size 32x32 --frame-count 6 --seed 7 --out-dir fx/standalone --sheet shots/fx_standalone.png
{"ok": true, "kinds": ["impact", "slash_arc", "explosion", "smoke_puff", "sparkle"], "out_dir": "fx/standalone", "source": null, "palette": ".../nes_flame_prop.gpl", "seed": 7, "frame_count": 6, "files": ["fx/standalone/impact_00.png", ..., "fx/standalone/sparkle_05.png"], ...}
```

![Contact sheet of the standalone effects in the nes_flame_prop palette: impact, slash_arc, explosion, smoke_puff and sparkle](../images/vfx/standalone-fx-sheet.png)

Without `--size`, each kind uses its own default canvas (for example 16x16 for `sparkle` and 24x24 for `impact`). Of these, only `sparkle` loops.

## Options

| Flag | What it does |
|---|---|
| `--kinds` | Comma-separated list of effects; mix sprite-derived and standalone kinds freely |
| `--source` | The master sprite; required by the six sprite-derived kinds |
| `--palette` | Bundled palette name or `.gpl` path |
| `--frame-count` | Frames per effect (default 6, at most 64) |
| `--size` | Canvas for standalone effects, at most 512x512 |
| `--seed` | Variation for the randomized kinds (default 0). Same seed, same pixels. |
| `--prefix` | File name prefix: `<prefix>_<kind>_NN.png`, or `<kind>_NN.png` without one |
| `--sheet`, `--sheet-cols` | A zoomed contact sheet for review, wrapping after `--sheet-cols` frames (default 12) |

The report's `animations` map groups the frames per effect at 12 fps, and `effects` lists each effect's size and the exact colors it used.

Mistakes are caught before anything is written:

```bash
$ mode8 fx --kinds hitflash --out-dir fx/x
{"ok": false, "error": {"type": "InputError", "msg": "fx kind(s) hitflash need a source sprite (--source master.png)", "param": "source"}}
$ mode8 fx --kinds explosion --palette nes_flame_prop --size 600x600 --out-dir fx/x
{"ok": false, "error": {"type": "InputError", "msg": "fx 'explosion' canvas must be at most 512x512, got 600x600", "param": "size"}}
```

## Check and ship the frames

Effect frames stay on the palette, so they pass lint against it:

```bash
$ mode8 verify --assets-dir fx/standalone --palette nes_flame_prop
{"ok": true, "assets_checked": 30, "assets_pass": true, "failed_assets": [], "pass": true}
```

Export them like any frames. A GIF is the quickest preview:

```bash
$ mode8 export fx/standalone/explosion_00.png fx/standalone/explosion_01.png fx/standalone/explosion_02.png fx/standalone/explosion_03.png fx/standalone/explosion_04.png fx/standalone/explosion_05.png --out-dir exports/fx --name explosion --formats gif --fps 12
{"ok": true, "name": "explosion", "out_dir": "exports/fx", "formats": ["gif"], "frame_count": 6, "frames": ["00", "01", "02", "03", "04", "05"], ..., "timing_sidecar": null, "files": ["exports/fx/explosion.gif"], "gif": {"path": "exports/fx/explosion.gif", "fps": 12, "scale": 4, "frames": 6}}
```

![The explosion effect as an animated GIF at 4x](../images/vfx/explosion.gif)

Notice that the export stripped the `explosion_` prefix from the frame names because it matches `--name`. For a game, export the whole `fx/standalone` folder with your engine's format; see [Exporting to Game Engines](exporting-to-engines.md).

> [!TIP]
> For a hit flash that has to match the exact frame being hit, run `--kinds hitflash` with that frame as `--source` instead of the master.

## See also

- [Palette Swaps](palette-swaps.md): color variants that keep every pixel in place
- [Animation](animation.md): the frames these effects decorate
- [Exporting to Game Engines](exporting-to-engines.md)
- [Limits](../reference/limits.md): FX canvas and frame caps
