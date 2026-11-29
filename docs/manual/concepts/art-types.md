---
title: Art Types
summary: The seven art-type profiles (sprite, topdown, portrait, isometric, scene, icon, tile) and the generation defaults each one picks.
order: 20
---

# Art Types

A side-view hero, a dialogue portrait and a seamless grass tile need very different treatment: different sizes, different AI presets, a transparent background or not, an outline or not, dithering or not. An **art type** is a named bundle of those defaults. Pick one with `--art-type` and Mode 8 sets everything up. Any flag you pass explicitly still wins.

## The seven profiles

| Art type | Makes | Default size | Preset | Background | Black outline | Color metric | Dither | Wraps |
|---|---|---|---|---|---|---|---|---|
| `sprite` | Side-view characters, enemies, bosses | 32x36 | `kleinedit` | transparent | yes | `redmean` | `none` | no |
| `topdown` | 3/4 top-down RPG heroes, NPCs, objects | 32x32 | `kleinedit` | transparent | yes | `oklab` | `none` | no |
| `portrait` | Dialogue portraits and busts | 64x64 | `style` | opaque | no | `oklab` | `bayer4` | no |
| `isometric` | 2:1 isometric blocks, towers, buildings | 64x64 | `style` | transparent | yes | `oklab` | `none` | no |
| `scene` | Widescreen cutscenes, backdrops, title screens | 320x180 | `style` | opaque | no | `oklab` | `bayer4` | no |
| `icon` | Inventory and ability icons | 24x24 | `style` | transparent | yes | `oklab` | `none` | no |
| `tile` | Seamless tiles and textures | 64x64 | `style` | opaque | no | `oklab` | `none` | X and Y |

What the columns mean:

- **Preset**: the ComfyUI workflow. `kleinedit` is draft-guided (it needs a `--draft`); `style` is text-to-image. See [Set up ComfyUI](../getting-started/comfyui-setup.md#the-three-presets).
- **Background**: transparent art types key the flat background to alpha *before* palette snapping, so no halo of background color survives. Opaque ones keep every pixel (`--bg opaque`).
- **Black outline**: a crisp 1px `#000000` outer outline that reads on any backdrop. See [palettes](palettes.md#black-is-reserved-for-the-outline).
- **Color metric**: how a pixel is matched to the nearest palette color. `oklab` is perceptual; `redmean` is the fast classic.
- **Dither**: ordered dithering during quantization. `bayer4` smooths gradients in big painterly images.
- **Wraps**: the result tiles seamlessly left/right (X) and up/down (Y).

Every art type except `sprite` also adds a short cue to your prompt (for example "seamless repeating tileable pixel art texture" for `tile`), unless your prompt already contains it.

## Using an art type

```bash
mode8 gen "smiling innkeeper, warm candlelight" \
  --art-type portrait --palette cutscene_painterly_48 --out assets/innkeeper_portrait.png
```

That one flag gives you a 64x64, opaque, outline-free, OKLab-matched, Bayer-dithered portrait from the `style` preset. Generation needs ComfyUI; see [generating sprites](../guides/generating-sprites.md) for an example of every art type.

## Overriding a default

Explicit flags always beat the profile:

| To change | Pass |
|---|---|
| Size | `--size WxH` (or a `--draft`, whose size is used) |
| Preset | `--preset kleinedit`, `zctrl` or `style` |
| Background | `--bg corners` (key the corner color), `--bg opaque` (never key), `--bg none` (the preset default) |
| Outline | `--outline-black` or `--no-outline-black` |
| Metric, dither | `--metric oklab` / `redmean`, `--dither none` / `bayer2` / `bayer4` / `checker` |
| Wrapping | `--tile-x` / `--no-tile-x`, `--tile-y` / `--no-tile-y` |
| Palette | `--palette NAME` or `--colors N` for an auto-palette |

For example, a parallax strip that should only wrap horizontally:

```bash
mode8 gen "distant mountain range at dusk" --art-type tile --no-tile-y --size 128x64 \
  --palette snes_16bit_overworld --out assets/parallax_mountains.png
```

Or a portrait that keeps silhouette locking from a bust draft:

```bash
mode8 gen "grizzled ship captain" --art-type portrait --preset kleinedit --draft drafts/bust.png \
  --palette cutscene_painterly_48 --out assets/captain.png
```

## Draft-guided or text-to-image

`sprite` and `topdown` default to `kleinedit`, which **requires** a pose draft. Characters should never be prompted blindly from text, so Mode 8 refuses to try, immediately and without contacting ComfyUI:

```bash
$ mode8 gen "knight" --art-type sprite --palette vibrant_16 --out a.png
{"ok": false, "error": {"type": "InputError", "msg": "--preset kleinedit requires --draft <1x_pose.png>"}}
```

Make a draft first (`mode8 draft knight_right ...` or `mode8 draft topdown_hero ...`). The other five art types default to text-to-image and need no draft, but you can add one with `--preset kleinedit --draft ...` when you want the silhouette locked. Useful drafts for that are `portrait_bust`, `isometric_block` and `isometric_tower`. See [drafts, rigs and parts](drafts-rigs-and-parts.md).

## Without an art type

`--art-type` is optional. Without it, `mode8 gen` uses the `kleinedit` preset (so it needs `--draft`), takes the size from the draft (or `--size`), matches colors with `redmean`, does not dither, does not wrap, and adds no outline unless you pass `--outline-black`. It also needs a `--palette` or `--colors N`:

```bash
$ mode8 gen "knight" --art-type icon --out a.png
{"ok": false, "error": {"type": "InputError", "msg": "mode8 gen needs --palette PALETTE or --colors N (auto palette)"}}
```

## Art types elsewhere

The art type is also recorded with an asset, and other tools use it:

- `mode8 import --art-type` and the MCP tool `mode8_project_create_asset` (`art_type`) store it in the asset's sidecar.
- The Studio's **Art Type** selector in the AI pane applies the same profile, and its **Starter Presets** in the New Asset dialog (Sprite, Top-Down, Portrait, Isometric, Scene / Title, Icon, Tile) fill in size, draft and palette.
- A `tile` asset turns on the Studio's 3x3 tiled canvas automatically, so you can paint across the seams.

## See also

- [Generating sprites](../guides/generating-sprites.md): every art type in action
- [Palettes](palettes.md): the color side of each profile
- [Drafts, rigs and parts](drafts-rigs-and-parts.md)
- [Tiles and autotiles](../guides/tiles-and-autotiles.md): deterministic tiles that need no AI at all
