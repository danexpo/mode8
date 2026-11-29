---
title: Kitchen Sink
summary: An unlisted test page that exercises every feature of the manual content contract, with `code` in the summary.
order: 999
---

# Kitchen Sink

This page is not in the navigation or the search index. The site builder (`site/tools/build_manual.py`) is developed against it: every construct the [content contract](index.md) allows appears here at least once. If something on this page renders wrong, the builder is wrong.

A second paragraph with **bold**, *italic*, ***bold italic***, `inline code`, a [relative link](guides/animation.md), a [link with an anchor](reference/cli.md#mode8-export), a [same-page link](#tables), an [external link](https://github.com/danexpo/mode8) and a bare URL: https://github.com/danexpo/mode8/blob/main/CHANGELOG.md. Press <kbd>Ctrl</kbd> + <kbd>Z</kbd> to undo.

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
- A second item with a [link](concepts/palettes.md) and **bold** text that runs long enough to wrap onto a second line on most screens, so the hanging indent can be checked.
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
mode8 export assets/hero --out-dir exports --name hero \
  --formats atlas,godot,gif --palette nes_crimson_hero
echo "$HOME/games" | head -n 1
```

A terminal transcript (a `bash` block whose lines start with `$ `):

```bash
$ mode8 --version
mode8 1.0.0
$ mode8 draft knight_right --palette nes_crimson_hero \
    --out drafts/hero.png
{"ok": true, "out": "drafts/hero.png", "archetype": "knight_right", "size": [32, 36]}
$ mode8 font --out-dir exports/font --scale 99
{"ok": false, "error": {"type": "InputError", "msg": "scale must be an integer in 1..16, got 99", "param": "scale"}}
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
| `--art-type` | str | `sprite` | `sprite`, `portrait`, `isometric`, `topdown`, `scene`, `icon`, `tile` | Asset-type profile supplying the preset, size, background, outline, metric, dither and tiling defaults. |
| `--emissive-min-lightness` | float | `0.58` | | Minimum OKLab lightness for preset-detected emissive pixels. |

## Images

A block image (real Mode 8 output, from another page's folder):

![The starter knight's animation frames as an animated GIF](images/index/hero.gif)

An image inline in a sentence ![a tiny sprite](images/index/hero.gif) continues the paragraph.

---

## See also

- [Manual home](index.md)
- [CLI reference](reference/cli.md)
