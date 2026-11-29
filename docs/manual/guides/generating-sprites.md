---
title: Generating Sprites
summary: Turn a pose draft and a prompt into a palette-locked master sprite with mode8 gen, repaint regions with mode8 inpaint, and snap existing images onto a pixel grid with mode8 pixelize.
order: 30
---

# Generating Sprites

This guide covers the three ways Mode 8 makes a *master* sprite, the single approved image that every animation, variant and export is built from. `mode8 gen` renders new art with a local diffusion model. `mode8 inpaint` repaints one region and leaves the rest of the sprite alone. `mode8 pixelize` turns an image you already have into clean, palette-locked pixel art. Each one ends the same way: transparency is keyed out *before* the colors are snapped to your palette, so the result has crisp edges and no stray halo colors.

> [!IMPORTANT]
> `mode8 gen` and `mode8 inpaint` need a running ComfyUI backend with the right models installed. Set that up first with [ComfyUI Setup](../getting-started/comfyui-setup.md). Everything else on this page (`mode8 draft`, `mode8 pixelize`, `mode8 lint`) runs on the CPU with no network.

## Check the backend first

`mode8 doctor` tells you whether generation can work right now. With ComfyUI stopped, it exits `1` and explains why:

```bash
$ mode8 doctor
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:8188", "presets": {"kleinedit": false, "zctrl": false, "style": false}, "missing_nodes": {}, "missing_models": [], "hints": ["Start ComfyUI (e.g. `python main.py --listen 127.0.0.1 --port 8188`) or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url (tried http://127.0.0.1:8188)."], "failure": {"type": "URLError", "msg": "<urlopen error [Errno 111] Connection refused>"}}
```

Run `mode8 doctor --preset kleinedit` to check only the models one preset needs. Mode 8 looks for ComfyUI at the first of these that is set: `--comfy-url` (on `doctor`, `gen`, `inpaint` and `cast`), the `COMFY_URL` environment variable, `comfy_url` in the nearest `mode8.toml` at or above the current folder, and finally `http://127.0.0.1:8188`. If you call `mode8 gen` while ComfyUI is down, nothing is written and the command exits `3` (a runtime error):

```bash
$ mode8 gen "8-bit knight, crimson cloak" --draft drafts/hero.png --palette nes_crimson_hero --art-type sprite --out assets/hero.png
{"ok": false, "error": {"type": "RuntimeError", "msg": "ComfyUI not reachable at http://127.0.0.1:8188 (<urlopen error [Errno 111] Connection refused>). Start ComfyUI, or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url."}}
```

## Start from a pose draft

Characters, enemies, mechs and ships should never come from a text prompt alone, because diffusion happily invents the wrong facing, scale and pose. Lock all of that in first with a tiny 1x *pose draft*. Drafts are instant, CPU-only and deterministic:

```bash
$ mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
{"ok": true, "out": "drafts/hero.png", "archetype": "knight_right", "size": [32, 36]}
$ mode8 draft topdown_hero --palette snes_16bit_overworld --out drafts/td.png
{"ok": true, "out": "drafts/td.png", "archetype": "topdown_hero", "size": [32, 32]}
```

![Six Mode 8 pose drafts: knight_right, topdown_hero, portrait_bust, isometric_block, mech_right and starfighter, shown at 3x](../images/generating-sprites/drafts.png)

From left to right: `knight_right`, `topdown_hero`, `portrait_bust`, `isometric_block`, `mech_right` and `starfighter`. There are 20 archetypes in all; `mode8 draft --help` lists them, and [Drafts, Rigs and Parts](../concepts/drafts-rigs-and-parts.md) explains how drafts, rigs and part maps fit together.

## Generate a master with mode8 gen

With ComfyUI running, hand `mode8 gen` your prompt, the draft and a palette:

```bash
mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --art-type sprite \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --n 3 --seed 1234 \
  --keep-candidates shots/hero_candidates \
  --sheet shots/hero_sheet.png \
  --out assets/hero.png
```

Here is what happens:

1. ComfyUI renders `--n` candidates (default 3, at most 16), using seeds `--seed`, `--seed`+1, and so on.
2. Each candidate has its background keyed to transparency, is shrunk to the target size and snapped onto the palette.
3. Each candidate is linted and scored. With a draft, the score rewards silhouette overlap with the draft (`draft_iou`) and penalizes a mirrored match, so a knight facing the wrong way loses.
4. The best candidate is written to `--out`. `--keep-candidates DIR` keeps every candidate (`cand_N.png`) and raw render (`raw_N.png`), and `--sheet` saves a zoomed contact sheet so you can compare them by eye.

The JSON report names the winner (`chosen_index`, `score`, `draft_iou`) and lists every candidate under `candidates`. Its top-level `pass` is the lint result of the chosen sprite. If even the best candidate fails lint, `mode8 gen` still writes it but exits `1`, so a script can stop and look.

> [!TIP]
> When `pass` is `false`, read `lint_errors` before re-rolling. A stray semi-transparent pixel or a few off-palette pixels are often quicker to repair with `mode8 lint --fix` (see [Quality Checks](quality-checks.md)) than with another generation.

### Pick an art type

`--art-type` loads a profile of sensible defaults for one kind of art. Any flag you pass yourself wins over the profile.

| `--art-type` | Preset | Default size | Transparent | 1px black outline | Metric | Dither | Wraps |
|---|---|---|---|---|---|---|---|
| `sprite` | `kleinedit` | 32x36 | yes | yes | `redmean` | `none` | no |
| `topdown` | `kleinedit` | 32x32 | yes | yes | `oklab` | `none` | no |
| `portrait` | `style` | 64x64 | no | no | `oklab` | `bayer4` | no |
| `isometric` | `style` | 64x64 | yes | yes | `oklab` | `none` | no |
| `scene` | `style` | 320x180 | no | no | `oklab` | `bayer4` | no |
| `icon` | `style` | 24x24 | yes | yes | `oklab` | `none` | no |
| `tile` | `style` | 64x64 | no | no | `oklab` | `none` | X and Y |

The art types are described in [Art Types](../concepts/art-types.md). A few examples that don't need a draft:

```bash
mode8 gen "smiling innkeeper, warm candlelight" --art-type portrait \
  --palette cutscene_painterly_48 --out assets/innkeeper_portrait.png
mode8 gen "ancient lighthouse on a cliff at sunset" --art-type scene \
  --size 480x270 --colors 32 --out assets/title_screen.png
mode8 gen "mossy cobblestone floor" --art-type tile \
  --palette snes_16bit_overworld --out assets/cobble_floor.png
```

### Presets

| `--preset` | Needs `--draft` | Good for |
|---|---|---|
| `kleinedit` | yes | Draft-guided characters (FLUX.2 Klein 4B). The only preset that accepts `--ref`, a style-reference image. |
| `zctrl` | yes | A faster draft-guided alternative with strict edge locking; `--strength` sets how hard the edges hold (default 0.78). |
| `style` | no | Text-to-image portraits, scenes, icons, isometric assets and seamless tiles. `--res` sets the render resolution (default 1024). |

Without `--art-type` the preset defaults to `kleinedit`. Asking for `kleinedit` or `zctrl` without a draft is an input error (exit `2`). Without `--size`, the size comes from the draft, else from the art type. `--workflow` swaps in your own ComfyUI API workflow template.

### Background, keying and outline

| Flag | What it does |
|---|---|
| `--bg corners` | Key the flat background (sampled at the corners) to transparency. |
| `--bg opaque` | Never key; keep a full-bleed image (scenes, portraits, tiles). |
| `--bg none` | Use the preset's own default. |
| `--key-color` | The chroma-key color the model paints behind the subject. `auto` (default) picks the candidate color furthest from every palette color, so the key never collides with the art; you can also name `magenta`, `green`, `cyan`, `blue`, `yellow`, `orange` or give `#rrggbb`. |
| `--key-tol` | Key tolerance (default 55). |
| `--no-despill` | Keep the key-tinted fringe pixels along the silhouette. By default they are cleaned before palette snapping. |
| `--outline-black` / `--no-outline-black` | Force or remove the 1px `#000000` outer outline, whatever the art type says. |

### Palette and quantization

- `--palette NAME_OR_PATH` locks the colors to a bundled palette or your own `.gpl`. Leave it out and pass `--colors N` to build an automatic N-color palette from the image instead. See [Palettes](../concepts/palettes.md).
- `--metric oklab` matches colors perceptually; `redmean` is the fast classic.
- `--dither none|bayer2|bayer4|checker` adds ordered dithering during quantization.
- `--tile-x` / `--tile-y` make the result wrap seamlessly; `--no-tile-x` / `--no-tile-y` switch wrapping off even for `--art-type tile`.

## Repaint one region with mode8 inpaint

`mode8 inpaint` re-renders only part of a finished master: a new helmet, a different weapon, a cleaner face. Pixels outside the mask are copied back byte-for-byte, so you can iterate one region at a time without the rest of the sprite drifting.

```bash
mode8 inpaint assets/hero.png "gilded horned helmet" \
  --mask masks/helm.png \
  --pins pins/hero_pins.png \
  --palette nes_crimson_hero \
  --out assets/hero_helmet.png
```

- **The mask** is a PNG the same size as the master. White (or opaque, if the mask uses transparency) means *repaint this*. A mask of the wrong size is an input error.
- **Pins** (`--pins`) mark hand-painted pixels that must survive even inside the mask.
- The outline is only re-inked inside the editable region. If the new shape needs a fresh outline at its border, paint the mask one pixel wider than the area you want changed.
- `--preset` is `kleinedit` (default) or `zctrl`. `--n`, `--seed`, `--sheet` and `--keep-candidates` work as they do for `gen`.

Like `gen`, `inpaint` needs ComfyUI and exits `1` when the chosen candidate fails lint.

## Pixelize an image you already have

`mode8 pixelize` needs no backend. It shrinks any image onto a pixel grid, keys the background to transparency *before* touching the colors, and then snaps the result onto a palette. Point it at a render, a photo-bashed concept or an upscaled screenshot:

```bash
$ mode8 pixelize flask_render.png --out flask_px.png --size 32x32 --palette vibrant_16 --bg corners
{"ok": true, "out": "flask_px.png", "size": [32, 32], "block": [16.0, 16.0], "colors_used": 4, "metric": "redmean", "dither": "none", "palette_colors": 16, "despill": true}
$ mode8 pixelize flask_render.png --out flask_dither.png --size 32x32 --palette vibrant_16 --bg corners --metric oklab --dither bayer4
{"ok": true, "out": "flask_dither.png", "size": [32, 32], "block": [16.0, 16.0], "colors_used": 6, "metric": "oklab", "dither": "bayer4", "palette_colors": 16, "despill": true}
$ mode8 pixelize flask_render.png --out flask_auto.png --size 32x32 --colors 6 --bg corners
{"ok": true, "out": "flask_auto.png", "size": [32, 32], "block": [16.0, 16.0], "colors_used": 6, "metric": "redmean", "dither": "none", "despill": true}
$ mode8 pixelize flask_render.png --out flask_nodespill.png --size 32x32 --palette vibrant_16 --bg corners --no-despill
{"ok": true, "out": "flask_nodespill.png", "size": [32, 32], "block": [16.0, 16.0], "colors_used": 5, "metric": "redmean", "dither": "none", "palette_colors": 16, "despill": false}
```

![Four pixelized flasks at 4x: with --no-despill (a pink fringe on the cork), the default snapped to vibrant_16, the same with OKLab matching and Bayer 4x4 dithering, and a 6-color auto palette](../images/generating-sprites/pixelize-results.png)

The source was a 512x512 render on a flat magenta background. `block` in the report is how many source pixels became one output pixel.

Like `gen`, `pixelize` *despills* by default (`"despill": true`): where a soft edge blends the subject into the key color, those tinted pixels are cleaned before palette snapping. The first flask above was made with `--no-despill`, and a magenta-tinted pixel survives on its cork; the default run removes it. Add `--preview N` to also write an N-times nearest-neighbor enlargement next to the output (`flask_px_x8.png` for `--preview 8`).

## Make it glow

Generation never decides what glows. Once you have a master, derive a normal map and an emission mask from it with `mode8 maps` or the `normal` / `emission` export formats; `--emissive` chooses which colors light up. See [Lighting Maps](lighting-maps.md).

## See also

- [Your First Project](../getting-started/first-project.md): draft, generate, animate and export from start to finish
- [Animation](animation.md): turn one master into pixel-locked frames
- [Quality Checks](quality-checks.md): lint, auto-fix and the advisory quality checks
- [Art Types](../concepts/art-types.md) and [Palettes](../concepts/palettes.md)
- [CLI Reference](../reference/cli.md): every `gen`, `inpaint` and `pixelize` flag
