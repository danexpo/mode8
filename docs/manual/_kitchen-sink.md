---
title: Kitchen Sink
summary: An unlisted test page that exercises every feature of the manual content contract, with `code` in the summary.
order: 999
---

# Kitchen Sink

This page is not in the navigation or the search index. The site builder (`site/tools/build_manual.py`) is developed against it: every construct the [content contract](index.md) allows appears here at least once. If something on this page renders wrong, the builder is wrong.

A second paragraph with **bold**, *italic*, ***bold italic***, `inline code`, a [relative link](make/animation.md), a [link with an anchor](reference/cli.md#mode8-export), a [same-page link](#tables), an [external link](https://github.com/danexpo/mode8) and a bare URL: https://github.com/danexpo/mode8/blob/main/CHANGELOG.md. Press <kbd>Ctrl</kbd> + <kbd>Z</kbd> to undo.

Underscores stay literal: snake_case_name and `--emissive-min-chroma`. Angle brackets stay literal too: `<name>_atlas.png`, and outside code, <name> and 3 < 4 > 2 & so on. Escapes: \*not italic\*, \`not code\`, a pipe \| and a backslash \\.

## Headings

### Third level

#### Fourth level

Text under the fourth level. Headings get GitHub-style anchors, and duplicates get a numeric suffix.

### snake_case_heading keeps its underscores

### `mode8 gen` and `--art-type`: code in a heading

### Third level

The heading above repeats "Third level", so its anchor is `#third-level-1`. [Jump to the first one](#third-level) or [to the second](#third-level-1), or [to the underscore one](#snake_case_heading-keeps-its-underscores).

## Lists

Unordered:

- One item with `code`.
- A second item with a [link](make/palettes.md) and **bold** text that runs long enough to wrap onto a second line on most screens, so the hanging indent can be checked.
  - A nested item, indented two spaces.
  - Another nested item.
- A third item.

Ordered:

1. First step.
2. Second step, with a nested ordered list:
   1. Nested one.
   2. Nested two.
3. Third step.

A loose list, with a paragraph and a code block inside an item:

1. Make a draft.

   The draft is a 1x pose, drawn on the CPU.

   ```bash
   mode8 draft slime --palette nes_flame_prop --out drafts/slime.png
   ```

2. Generate over it.

## Code

Every contract language. Bash:

```bash
# A comment
mode8 draft slime --out drafts/slime.png \
  --palette nes_crimson_hero
echo "$HOME/games" | head -n 1
```

A terminal transcript (a `bash` block whose lines start with `$ `), whose last command fails on purpose:

```bash exit=2
$ mode8 --version
mode8 1.0.0
$ mode8 draft knight_right --palette nes_crimson_hero \
    --out drafts/hero.png
✓ Drafted knight_right (64x72) → drafts/hero.png

Next:
  mode8 gen 'armored knight with plumed helm, side view, facing right' --draft drafts/hero.png --out sprites/hero.png   # needs ComfyUI
  mode8 anim drafts/hero.png --rig humanoid --out-dir frames/hero
  mode8 studio .
$ mode8 font --out-dir exports/font --scale 99
error: scale must be an integer in 1..16, got 99
  example: mode8 font --out-dir exports/font --outline '#000000' --scale 2
```

JSON, with a trimmed part:

```json
{
  "ok": true,
  "frame_count": 9,
  "pivot": [17, 36],
  "ratio": 0.817,
  "skipped": null,
  ...
}
```

Python:

```python
from mode8 import lint_image, InputError

def check(path: str) -> bool:
    """Lint one sprite."""
    try:
        report = lint_image(path, palette="nes_crimson_hero")  # a comment
    except InputError as exc:
        print(f"bad input: {exc}")
        return False
    return report["pass"] and report["metrics"]["colors"] <= 16
```

TOML:

```toml
# mode8.toml
version = 1

[project]
name = "my-game"
palette = "nes_master_gothic"
pixel_perfect = true
```

GDScript:

```gdscript
extends CharacterBody2D

@onready var sprite: AnimatedSprite2D = $AnimatedSprite2D

func _ready() -> void:
    sprite.sprite_frames = load("res://assets/hero.tres")  # the export
    sprite.play(&"walk")
```

Lua:

```lua
local sheet = love.filesystem.load("hero.lua")()
-- draw with the pivot as the origin
for name, f in pairs(sheet.frames) do
  print(name, f.x, f.y)
end
```

JavaScript:

```js
import { Assets, AnimatedSprite } from "pixi.js";
const sheet = await Assets.load("hero_pixi.json"); // PixiJS v8
const walk = new AnimatedSprite(sheet.animations.walk);
walk.animationSpeed = 8 / 60;
```

CSS:

```css
/* scale a sprite 4x */
.m8-hero { image-rendering: pixelated; transform: scale(4); }
@media (prefers-reduced-motion: reduce) { .m8-hero { animation: none; } }
```

HTML:

```html
<link rel="stylesheet" href="hero.css">
<div class="m8-hero m8-hero--anim-walk"></div> <!-- a playing animation -->
```

Plain text, including box-drawing characters and a very long line that has to scroll sideways:

```text
my-game/
├── mode8.toml
├── assets/
│   └── hero/
│       ├── master.png
│       └── frames/
└── exports/
this line is deliberately far too long to fit in the column so that horizontal scrolling inside the code block can be checked on a narrow phone screen
```

## Callouts

> [!NOTE]
> A note, with `code` and a [link](reference/faq.md).

> [!TIP]
> A tip that has two paragraphs.
>
> This is the second one, with a list:
>
> - one
> - two

> [!WARNING]
> `mode8 lint --fix` rewrites the sprite in place unless you pass `--out`.

> [!IMPORTANT]
> Never drop `expected_sha256` to force a write.

> A plain blockquote, with *emphasis*.
> It continues on a second source line.

## Tables

| Format | Writes | Stability |
| :--- | :--- | :---: |
| `atlas` | `<name>_atlas.png`, `<name>_atlas.json` | stable |
| `unity` | `<name>_atlas.png.meta` | **experimental** |
| `gif` | A preview, e.g. `mode8 ... \| head` in a cell | stable |

A table with right alignment and color swatches:

| Color | Name | Lightness |
|---|---|---:|
| `#5ee6c8` | Mint | 0.84 |
| `#ff6b5e` | Coral | 0.70 |
| `#0d0f18` | Ink | 0.17 |

A wide table that has to scroll on a phone:

| Flag | Type | Default | Choices | Description |
|---|---|---|---|---|
| `--art-type` | str | `sprite` | `sprite`, `portrait`, `isometric`, `topdown`, `scene`, `icon`, `tile` | Art-type profile supplying the preset, size, background, outline, metric, dither and tiling defaults. |
| `--emissive-min-lightness` | float | `0.58` | | Minimum OKLab lightness for preset-detected emissive pixels. |

## Images

A block image with a caption (real Mode 8 output, from another page's folder; while the media manifest has not made it yet, a marked "pending" frame of its size):

![The starter knight's walk as an animated GIF](images/make/animation-hero-walk.gif "The caption: the humanoid rig's walk, at 4x")

A block image without a caption:

![The knight_right draft](images/start/first-character-draft.png)

An image inline in a sentence ![a tiny sprite](images/make/animation-hero-walk.gif) continues the paragraph.

A terminal transcript whose output is long folds after 12 lines:

```bash
$ mode8 list archetypes
20 archetypes
  humanoid_right        64x72 hooded wanderer with a cloak and a staff · side
                        faces right · rig humanoid · 16 poses
  humanoid_left         64x72 hooded wanderer with a cloak and a staff · side
                        faces left · rig humanoid · 16 poses
  quadruped_left        80x56 wolf · side · faces left · rig quadruped
                        16 poses
  quadruped_right       80x56 wolf · side · faces right · rig quadruped
                        16 poses
  boss_quadruped_left   144x144 armored antlered beast · side · faces left
                        rig boss_quadruped · 17 poses
  boss_quadruped_right  144x144 armored antlered beast · side · faces right
                        rig boss_quadruped · 17 poses
  flyer                 48x48 bat-winged flyer, hovering · front · rig flyer
                        9 poses
  shrine                48x80 stone shrine with a glowing gem · front
  slime                 48x40 slime · side · rig blob · 22 poses
  knight_right          64x72 armored knight with plumed helm, flowing cloak,
                        kite shield and sword
                        side · faces right · rig humanoid · 16 poses
  knight_left           64x72 armored knight with plumed helm, flowing cloak,
                        kite shield and sword
                        side · faces left · rig humanoid · 16 poses
  adventurer_right      64x72 uncloaked adventurer, sword held low · side
                        faces right · rig humanoid · 16 poses
  adventurer_left       64x72 uncloaked adventurer, sword held low · side
                        faces left · rig humanoid · 16 poses
  topdown_hero          48x48 top-down hero with a sword · 3/4 top-down
                        faces down · rig topdown · 16 poses
  portrait_bust         96x96 head-and-shoulders dialogue portrait · 3/4 bust
                        faces right
  isometric_block       96x96 stone house block with a flat roof
                        2:1 dimetric
  isometric_tower       96x120 stone tower with a pyramid roof · 2:1 dimetric
  mech_right            96x96 bipedal mech with an arm cannon · side
                        faces right · rig mech · 16 poses
  mech_left             96x96 bipedal mech with an arm cannon · side
                        faces left · rig mech · 16 poses
  starfighter           64x64 starfighter · top-down · faces up · rig vehicle

Next:
  mode8 draft knight_right --pose walk_0 --out drafts/hero_walk_0.png
```

One that fails on purpose shows its exit code:

```bash exit=2
$ mode8 draft knight --out hero.png
error: unknown archetype 'knight'
  did you mean knight_right or knight_left?
  all of them: mode8 list archetypes
```

A file the next command reads, shown with its name:

```json file=rigs/bob.json
{"name": "bob", "frames": {"idle": {}}}
```

---

## See also

- [Manual home](index.md)
- [CLI reference](reference/cli.md)
