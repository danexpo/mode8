---
title: Lighting Maps
summary: Derive pixel-crisp normal maps and emission masks from your sprites with mode8 maps, and choose what glows with the --emissive presets.
order: 80
---

# Lighting Maps

Dynamic 2D lights make pixel art pop: a torch that lights one side of a knight, a mech's reactor glowing in a dark hangar. For that an engine needs two extra images per sprite. A **normal map** says which way each pixel faces, so lights can shade it. An **emission mask** says which pixels glow on their own. `mode8 maps` derives both from the sprite's own pixels, with no painting and no diffusion. The normals are quantized into a few directions, so the light falls in crisp pixel bands instead of smooth 3D gradients.

## Make maps for a sprite

The sci-fi starter's mech is a good subject: it has bright orange accents that should glow.

```bash
mode8 init scifi-game --template scifi
cd scifi-game
```

```bash
$ mode8 maps assets/mech/master.png --out-dir exports/mech_maps --name mech
{"ok": true, "out_dir": "exports/mech_maps", "count": 1, "files": ["exports/mech_maps/mech_n.png", "exports/mech_maps/mech_e.png"], "normal_files": ["exports/mech_maps/mech_n.png"], "emission_files": ["exports/mech_maps/mech_e.png"], "emissive_pixels": 172, "bevel": 2.5, "strength": 2.0, "levels": 8, "emissive": "auto", "emissive_min_chroma": 0.13, "emissive_min_lightness": 0.58, "emissive_exclude": [], "emissive_coverage": 0.1607, "warnings": [], "parts": null, "maps": [...]}
```

![The mech sprite, its quantized normal map and its emission mask, side by side at 5x](../images/lighting-maps/mech-maps.png)

From left to right: the sprite, `mech_n.png` and `mech_e.png`. The normal map uses the Godot 4 / OpenGL convention: red points right, green points up, blue points out of the screen, and a flat pixel is `(128, 128, 255)`. The emission mask keeps the glowing pixels in their own colors and leaves everything else transparent. Both line up pixel for pixel with the sprite.

### Naming

Output files are `<stem>_n.png` and `<stem>_e.png`. A project master is always called `master.png`, so pass `--name`: with one input it replaces the stem (`mech_n.png`); with several inputs it becomes a prefix (`mech_idle_n.png`). Give `maps` a folder to process every frame in it:

```bash
$ mode8 maps assets/mech/frames --out-dir exports/mech_frames_maps --emissive flame
{"ok": true, "out_dir": "exports/mech_frames_maps", "count": 9, "files": ["exports/mech_frames_maps/breath_n.png", "exports/mech_frames_maps/breath_e.png", "exports/mech_frames_maps/fire_n.png", ...], ...}
```

## Choose what glows with --emissive

| `--emissive` | What glows |
|---|---|
| `auto` (default) | Bright, saturated accents such as gems, neon and flames. Foliage-safe, so grass and leaves stay unlit. |
| `neon` | Cool neon and magic hues: cyan, blue, violet, magenta |
| `flame` | Warm fire, embers and gold |
| `none` | Nothing. Must be used on its own. |
| `#rrggbb,...` | Exactly these colors. Mix with a preset, for example `neon,#ffcc00`. |

The mech's accents are orange, so `neon` finds nothing to light:

```bash
$ mode8 maps assets/mech/master.png --out-dir exports/mech_neon --name mech --emissive neon
{"ok": true, ..., "emissive_pixels": 0, ..., "emissive": "neon", ..., "emissive_coverage": 0.0, "warnings": [], ...}
```

The presets only light pixels whose OKLab chroma is at least `--emissive-min-chroma` (default 0.13) and whose lightness is at least `--emissive-min-lightness` (0 to 1, default 0.58). Raise them to make the selection stricter.

### When too much glows

A sprite made mostly of bright, saturated colors can light up almost entirely, which looks like a glow-stick rather than a knight. The report warns when more than 25% of the opaque pixels are emissive. The platformer hero, all red cloak and bright blue trim, trips it:

```bash
$ mode8 maps ../my-game/assets/hero/master.png --out-dir exports/hero_maps --name hero
{"ok": true, ..., "emissive_pixels": 235, ..., "emissive_coverage": 0.4728, "warnings": ["emission_coverage_high: 47% of the opaque pixels in master.png are emissive (> 25%); try emissive='neon' or 'flame', an exclude color list, or a higher min_chroma / min_lightness"], ...}
```

`--emissive-exclude` takes colors that must never glow. Excluding the cloak red leaves only the trim:

```bash
$ mode8 maps ../my-game/assets/hero/master.png --out-dir exports/hero_maps --name hero --emissive-exclude '#e03028'
{"ok": true, ..., "emissive_pixels": 117, ..., "emissive_exclude": ["#e03028"], "emissive_coverage": 0.2354, "warnings": [], ...}
```

`none` really does have to stand alone:

```bash
$ mode8 maps ../my-game/assets/hero/master.png --out-dir exports/hero_maps --name hero --emissive 'none,#3cbcfc'
{"ok": false, "error": {"type": "InputError", "msg": "emissive 'none' cannot be combined with other presets or colors", "param": "emissive"}}
```

## Shape the normals

| Flag | Default | What it does |
|---|---|---|
| `--bevel` | 2.5 | How far in from the silhouette edge, in pixels, the surface curves |
| `--strength` | 2.0 | How steep the bevel is; higher means stronger shading |
| `--levels` | 8 | How many light directions the normals snap to. `0` keeps smooth, unquantized normals. |
| `--parts` | none | A part-label map, so limbs and weapons bevel separately from the torso |

A part map is the same indexed PNG that drives animation (see [Animation](animation.md)). With one, an arm in front of the body gets its own rim of shading instead of melting into the torso.

## In a game engine

`mode8 maps` writes one pair of maps per sprite, which suits any engine or your own atlas packer. If you use Godot 4, let the exporter do it per atlas instead: `mode8 export --formats ...,normal,emission` packs the maps into atlases aligned with the sprite atlas and writes a `CanvasTexture` and an emission material for you. The same `--emissive`, `--bevel`, `--strength`, `--levels` and `--parts` flags apply. See [Godot 4 Scenes](godot.md).

## See also

- [Godot 4 Scenes](godot.md): lit atlases, emission materials and playable scenes
- [Exporting to Game Engines](exporting-to-engines.md)
- [Drafts, Rigs and Parts](../concepts/drafts-rigs-and-parts.md): where part maps come from
- [CLI Reference](../reference/cli.md)
