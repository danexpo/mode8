---
title: Exporting to Game Engines
summary: Pack sprite frames into an atlas and export them for Godot 4, PixiJS, Phaser 3, LÖVE, plain CSS, an indexed-palette PNG or Unity (experimental) with mode8 export --formats.
order: 130
---

# Exporting to Game Engines

`mode8 export` takes a folder of frames and packs them into one atlas image, then writes whatever your engine needs to load it: frame rectangles, animation lists with timing, and a shared pivot at the character's feet so the sprite never slides when it switches animation. One command can serve several engines at once, because every format reuses the same packed atlas.

The examples run inside the platformer starter project (`mode8 init my-game --template platformer`), whose hero comes with nine finished frames.

## The default export

With no `--formats`, you get the core trio: a packed atlas with JSON, a Godot 4 `SpriteFrames` resource and a preview GIF.

```bash
$ mode8 export assets/hero/frames --out-dir exports/hero --name hero --animations assets/hero/master.m8.json
{"ok": true, "name": "hero", "out_dir": "exports/hero", "formats": ["atlas", "godot", "gif"], "frame_count": 9, "frames": ["windup", "attack", "hurt", "idle", "jump", "walk_0", "walk_1", "walk_2", "walk_3"], "sources": [...], "skipped": [], "animations": {"attack": {"frames": ["windup", "attack"], "fps": 10, "loop": false}, "hurt": {"frames": ["hurt"], "fps": 8, "loop": false}, "idle": {"frames": ["idle"], "fps": 4, "loop": true}, "jump": {"frames": ["jump"], "fps": 8, "loop": false}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}}, "timing_sidecar": null, "files": ["exports/hero/hero_atlas.png", "exports/hero/hero.tres", "exports/hero/hero_atlas.json", "exports/hero/hero.gif"], "atlas": {"image": "exports/hero/hero_atlas.png", "json": "exports/hero/hero_atlas.json", "size": [100, 112], "frames": 9}, "godot": {"tres": "exports/hero/hero.tres", "atlas_res_path": "res://assets/hero_atlas.png", "animations": ["attack", "hurt", "idle", "jump", "walk"], "frames": 9}, "gif": {"path": "exports/hero/hero.gif", "fps": 8, "scale": 4, "frames": 9}}
```

![The packed hero atlas: nine 32x36 frames on a 3 by 3 grid with 1px padding, packed animation by animation (windup and attack first), shown at 4x](../images/exporting-to-engines/hero-atlas.png)

Inputs can be a folder or a list of PNG files (up to 256 frames). The frame names come from the file names; if a file name starts with `<name>_`, that part is dropped, so `hero_walk_0.png` exported with `--name hero` becomes the frame `walk_0`.

Frames are packed animation by animation, so every animation occupies a contiguous run of frames (`windup` and `attack` come first above). That keeps every engine format consistent: the atlas JSON's `meta.frameTags`, for example, has a tag for each of the five animations.

### Where animation timing comes from

Mode 8 groups frames into animations by their names: `walk_0`..`walk_3` become `walk`, `windup` + `attack` become `attack`. Timing comes from, in order of preference:

1. `--animations FILE`: a JSON file of `{anim: {frames, fps, loop}}`, an asset sidecar such as `assets/hero/master.m8.json` (the timing Studio and the starter templates record), or a `mode8 anim` timing sidecar. That is where the 10 fps attack above came from.
2. A `<prefix>.anim.json` timing sidecar that `mode8 anim` wrote next to the frames. It is picked up automatically and reported as `timing_sidecar`.
3. Otherwise: names are grouped automatically and use `--fps` (default 8, at most 60), with a slower idle. Without any sidecar the same attack plays at 8 fps, and `timing_sidecar` is `null`.

Frames straight from `mode8 anim` need no flag at all:

```bash
$ mode8 export anim/hero --out-dir exports/anim_hero --name hero
{"ok": true, "name": "hero", "out_dir": "exports/anim_hero", "formats": ["atlas", "godot", "gif"], "frame_count": 9, "frames": ["idle", "walk_0", "walk_1", "walk_2", "walk_3", "jump", "windup", "attack", "hurt"], ..., "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}, "jump": {"frames": ["jump"], "fps": 8, "loop": false}, "attack": {"frames": ["windup", "attack"], "fps": 10, "loop": false}, "hurt": {"frames": ["hurt"], "fps": 8, "loop": false}}, "timing_sidecar": "anim/hero/hero.anim.json", ...}
```

(`anim/hero` here holds the frames made in [Animation](animation.md).)

### The preview GIF

The GIF plays every exported frame in packing order at `--fps`, scaled up by `--gif-scale` (default 4, at most 16). To preview one animation, export just its frames:

```bash
$ mode8 export assets/hero/frames/walk_0.png assets/hero/frames/walk_1.png assets/hero/frames/walk_2.png assets/hero/frames/walk_3.png --out-dir exports/preview --name hero_walk --formats gif
{"ok": true, "name": "hero_walk", "out_dir": "exports/preview", "formats": ["gif"], "frame_count": 4, "frames": ["walk_0", "walk_1", "walk_2", "walk_3"], ..., "animations": {"walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}}, "timing_sidecar": null, "files": ["exports/preview/hero_walk.gif"], "gif": {"path": "exports/preview/hero_walk.gif", "fps": 8, "scale": 4, "frames": 4}}
```

![The hero's walk cycle exported as a 4x GIF](../images/exporting-to-engines/hero-walk.gif)

## All the formats

| `--formats` | Writes | For | Stability |
|---|---|---|---|
| `atlas` | `<name>_atlas.png`, `<name>_atlas.json` | Any engine; JSON-hash layout with frame `duration`s and animations | stable |
| `godot` | `<name>.tres` | Godot 4 `SpriteFrames` | stable |
| `gif` | `<name>.gif` | Previews, docs, chat | stable |
| `godot_scene`, `normal`, `emission` | `.tscn` scene, lighting atlases | Godot 4, see [Godot 4 Scenes](godot.md) | stable |
| `pixi` | `<name>_pixi.json` | PixiJS v8 spritesheet | stable |
| `phaser` | `<name>_phaser_atlas.json`, `<name>_phaser_anims.json` | Phaser 3 | stable |
| `love2d` | `<name>.lua` | LÖVE | stable |
| `css` | `<name>.css`, `<name>_demo.html` | Plain HTML pages, no script | stable |
| `indexed` | `<name>_indexed.png`, `<name>.hex` | Retro engines, palette shaders, pixel editors | stable |
| `unity` | `<name>_atlas.png.meta` | Unity 2D (2021 LTS, 2022 LTS, Unity 6) | **experimental** |

Whenever you ask for an engine format, `<name>_atlas.png` and `<name>_atlas.json` are written too, because the engine files point at them. Each engine's part of the report sits under its format name and carries a `stability` tag. The exact keys of every file are listed in [Engine Formats](../reference/engine-formats.md).

## Web and other engines in one go

```bash
$ mode8 export assets/hero/frames --out-dir exports/web --name hero --formats pixi,phaser,love2d,css,indexed --palette nes_master_gothic --animations assets/hero/master.m8.json --master assets/hero/master.png
{"ok": true, "name": "hero", "out_dir": "exports/web", "formats": ["pixi", "phaser", "love2d", "css", "indexed"], ..., "files": ["exports/web/hero_atlas.png", "exports/web/hero_atlas.json", "exports/web/hero_pixi.json", "exports/web/hero_phaser_atlas.json", "exports/web/hero_phaser_anims.json", "exports/web/hero.lua", "exports/web/hero.css", "exports/web/hero_demo.html", "exports/web/hero_indexed.png", "exports/web/hero.hex"], ..., "pixi": {"spritesheet_json": "exports/web/hero_pixi.json", ..., "pivot_clamped": [], "stability": "stable"}, "phaser": {"atlas_json": "exports/web/hero_phaser_atlas.json", "anims_json": "exports/web/hero_phaser_anims.json", ..., "animations": ["hero_attack", "hero_hurt", "hero_idle", "hero_jump", "hero_walk"], "pivot_clamped": [], "stability": "stable"}, "love2d": {"module_lua": "exports/web/hero.lua", ...}, "css": {"stylesheet": "exports/web/hero.css", "demo_html": "exports/web/hero_demo.html", ..., "class_prefix": "m8-hero", ...}, "indexed": {"png": "exports/web/hero_indexed.png", "hex": "exports/web/hero.hex", ..., "colors": 33, "transparent_index": 0, "stability": "stable"}}
```

### The feet pivot

Every format shares one pivot: the feet of `--master` if you pass it, else of the `idle` frame, else of the first frame. Frames sit top-left aligned in equal cells, so the pivot is the same pixel in every frame; for the hero it is `(18, 36)`. Engines that want a normalized anchor (PixiJS, Unity) get it per frame. If a frame is too small to contain the pivot, its anchor is clamped into the frame and the frame is listed under `pivot_clamped` in that engine's report.

### PixiJS v8

Each texture's `defaultAnchor` is the feet pivot, and fps and loop sit under `meta.mode8`:

```js
import { AnimatedSprite, Assets, TextureStyle } from "pixi.js";
TextureStyle.defaultOptions.scaleMode = "nearest";           // crisp pixels
const sheet = await Assets.load("hero_pixi.json");
const walk = new AnimatedSprite(sheet.animations.walk);
const meta = sheet.data.meta.mode8.animations.walk;
walk.animationSpeed = meta.fps / 60;
walk.loop = meta.loop;
walk.play();
app.stage.addChild(walk);
```

### Phaser 3

The texture key must be the export `--name`, because the animation file refers to it. Animations are registered as `<name>_<animation>`:

```js
// new Phaser.Game({ pixelArt: true, ... })
preload() {
  this.load.atlas("hero", "hero_atlas.png", "hero_phaser_atlas.json");  // per-frame feet anchor -> sprite origin
  this.load.animation("hero_anims", "hero_phaser_anims.json");          // registers hero_idle, hero_walk, ...
}
create() {
  this.add.sprite(160, 120, "hero").play("hero_walk");
}
```

### LÖVE

`hero.lua` returns a table with the image name, frame rectangles, the pivot and the animations. Draw with the pivot as the origin so the feet land on `(x, y)`:

```lua
local sheet = love.filesystem.load("hero.lua")()
local image = love.graphics.newImage(sheet.image)
image:setFilter("nearest", "nearest")
local quads = {}
for name, f in pairs(sheet.frames) do
  quads[name] = love.graphics.newQuad(f.x, f.y, f.w, f.h, image:getDimensions())
end
local walk = sheet.animations.walk            -- { frames = {...}, fps = 8, loop = true }
love.graphics.draw(image, quads[walk.frames[1]], x, y, 0, 1, 1, sheet.pivot.x, sheet.pivot.y)
```

### CSS sprites

No script at all: one class per frame and one per animation, driven by `steps()` keyframes. Open `hero_demo.html` in a browser to see every frame and animation:

```html
<link rel="stylesheet" href="hero.css">
<div class="m8-hero m8-hero--idle"></div>        <!-- one static frame -->
<div class="m8-hero m8-hero--anim-walk"></div>   <!-- a playing animation -->
```

### Indexed-palette PNG

`<name>_indexed.png` is a palette-mode PNG: index 0 is transparent and the following entries are the `--palette` colors in order, plus pure black when the art uses it as the outline and the palette lacks it (33 colors for the hero above). `<name>.hex` lists the same opaque colors, one `rrggbb` per line. Without `--palette`, the table is built from the colors the frames actually use.

The palette must really fit the art. A semi-transparent pixel or an off-palette color stops the export before anything is written:

```bash
$ mode8 export assets/hero/frames --out-dir exports/x --name hero --formats indexed --palette nes_crimson_hero
{"ok": false, "error": {"type": "InputError", "msg": "indexed export found 2 off-palette color(s): #101834, #3cbcfc", "param": "palette"}}
```

### Unity (experimental)

```bash
$ mode8 export assets/hero/frames --out-dir exports/unity --name hero --formats unity --pixels-per-unit 16 --guid-namespace my-game --animations assets/hero/master.m8.json
{"ok": true, ..., "files": ["exports/unity/hero_atlas.png", "exports/unity/hero_atlas.json", "exports/unity/hero_atlas.png.meta"], ..., "unity": {"meta": "exports/unity/hero_atlas.png.meta", "files": ["exports/unity/hero_atlas.png.meta"], "guid": "28ff9fe068a28d4ecd013dbbdaa1b36e", "pixels_per_unit": 16, "sprite_count": 9, "pivot_clamped": [], "stability": "experimental"}}
```

Put `hero_atlas.png` and `hero_atlas.png.meta` side by side in your Unity project's `Assets/`. The atlas imports as a Sprite (2D and UI) in Multiple mode, with point filtering, no compression and one sprite per frame pivoted at the feet. `--pixels-per-unit` (default 16) sets the scale. The GUIDs are derived from the export name, so re-exporting keeps your prefab and animation references; pass `--guid-namespace` (your project's name, say) if two projects export the same name into one Unity project.

> [!WARNING]
> `unity` is the only experimental export format. Unity's importer schema varies between versions, so the `.meta` layout may still change in a minor release. Every other format is stable and only changes with a changelog entry. See [Stability and Versioning](../reference/stability-and-versioning.md).

## Other options

| Flag | Default | What it does |
|---|---|---|
| `--name` | `sprite` | Base name of every file; must be a plain file stem |
| `--padding` | 1 | Transparent pixels between atlas frames (0 to 64) |
| `--fps` | 8 | Frame rate for the GIF and for inferred animations (1 to 60) |
| `--gif-scale` | 4 | GIF upscale (1 to 16) |
| `--godot-res-prefix` | `res://assets` | The `res://` folder Godot resources point at |

Bad names, formats and values are refused before any file is written, with exit `2`:

```bash
$ mode8 export assets/hero/frames --out-dir exports/x --name hero --formats pixi,unreal
{"ok": false, "error": {"type": "InputError", "msg": "unknown export format(s) unreal; choose from atlas, godot, gif, godot_scene, normal, emission, pixi, phaser, love2d, css, indexed, unity", "param": "formats"}}
$ mode8 export assets/hero/frames --out-dir exports/x --name ../hero
{"ok": false, "error": {"type": "InputError", "msg": "invalid export name '../hero': use 1-128 letters, digits, '_', '-' or '.', starting alphanumeric, without '..'"}}
$ mode8 export assets/hero/frames --out-dir exports/x --name hero --gif-scale 100
{"ok": false, "error": {"type": "InputError", "msg": "gif_scale must be within 1..16, got 100", "param": "gif_scale"}}
```

## See also

- [Godot 4 Scenes](godot.md): playable scenes, hitboxes and lighting atlases
- [Engine Formats](../reference/engine-formats.md): every file and key, per format
- [Animation](animation.md): where the frames come from
- [Aseprite](aseprite.md): export frames as an `.aseprite` file instead
- [Bitmap Fonts](bitmap-fonts.md) and [UI Kits](ui-kits.md): the other engine-ready exports
