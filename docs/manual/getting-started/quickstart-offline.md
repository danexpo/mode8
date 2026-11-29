---
title: Offline Quickstart
summary: Try the whole toolchain on a starter project in a few minutes, with no GPU, no ComfyUI and no network.
order: 20
---

# Offline Quickstart

You do not need a GPU to get a feel for Mode 8. Everything except `mode8 gen`, `mode8 inpaint`, `mode8 cast` (without `--dry-run`) and `mode8 setup` runs on the CPU. In this quickstart you scaffold a finished starter project, lint it, export it for two engines, make a palette-swapped variant, check the animation, and draw some brand-new art. All offline.

Every command below was run for real; the output is what Mode 8 printed (long lines trimmed with `...`).

## 1. Create a starter project

```bash
$ mode8 init ./my-platformer --template platformer
{"ok": true, "project_root": ".../my-platformer", "template": "platformer", "palette": "nes_master_gothic", ...
 "assets": ["hero", "slime", "brick", "platform", "stairs", "torch", "chest", "heart", "coin", "ui_dialog_box", "ui_panel", "ui_button", "ui_slot_frame", "ui_health_bar"],
 ..., "pass": true, "lint": {"pass": true, "checked": 14, "failed": []}, "next": [...]}
```

In under two seconds you have a project folder with a knight hero (plus nine animation frames), a slime, tiles, props, a UI kit and a bitmap font. They are all drawn by Mode 8's deterministic generators, so every run makes identical PNGs. Every asset already passes lint against the template palette, `nes_master_gothic`.

The report's `next` list suggests follow-up commands. [Starter templates](starter-templates.md) describes all four genres.

## 2. Lint the hero

`mode8 lint` checks the contract that every Mode 8 sprite keeps: binary alpha, the expected size, only palette colors, one clean silhouette. `--quality` adds three advisory craft checks on top.

```bash
$ mode8 lint my-platformer/assets/hero/master.png --palette nes_master_gothic --quality
{"ok": true, "file": "my-platformer/assets/hero/master.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [],
 "metrics": {"opaque_pixels": 497, "colors": 5, "components": 1},
 "quality": {"pass": true, "score": 8.923, "score_experimental": true, "rules": ["orphan_pixels", "jaggies", "ramp_harmony"], "size": [32, 36], "issues": [],
   "metrics": {"orphan_pixels": 2, "orphan_ratio": 0.0054, "jaggy_kinks": 2, "ramp_count": 4, "ramp_issues": 0, "near_duplicate_pairs": 0, "rare_colors": 0}}}
```

The top-level `"pass": true` is what counts: the sprite is engine-ready, and the command exits `0`. The quality section is advice: it grades the craft of the pixels themselves (stray single pixels, uneven staircase edges, and the shading ramps among the colors the sprite actually uses). It never fails a build unless you add `--quality-strict`. [Quality checks](../guides/quality-checks.md) explains the rules.

## 3. Export the hero for Godot, PixiJS and Phaser

```bash
mode8 export my-platformer/assets/hero/frames --out-dir my-platformer/exports/hero --name hero \
  --formats atlas,godot,gif,godot_scene,pixi,phaser \
  --animations my-platformer/assets/hero/master.m8.json --master my-platformer/assets/hero/master.png
```

The report lists every file it wrote:

```text
"files": [
  "my-platformer/exports/hero/hero_atlas.png",
  "my-platformer/exports/hero/hero.tres",
  "my-platformer/exports/hero/hero.tscn",
  "my-platformer/exports/hero/hero_atlas.json",
  "my-platformer/exports/hero/hero_pixi.json",
  "my-platformer/exports/hero/hero_phaser_atlas.json",
  "my-platformer/exports/hero/hero_phaser_anims.json",
  "my-platformer/exports/hero/hero.gif"
]
```

That is a packed atlas, a Godot 4 `SpriteFrames` resource, a playable Godot scene with hitboxes, a PixiJS spritesheet, Phaser 3 atlas and animation files, and a preview GIF:

![The platformer hero's frames as the preview GIF written by mode8 export](../images/quickstart-offline/hero.gif)

`--animations` points at the asset's sidecar, `master.m8.json`, so the export keeps the animation timing recorded there (idle at 4 fps, a one-shot attack at 10 fps, and so on). `--master` gives every frame the same feet pivot, so the hero never slides between animations. More in [exporting to engines](../guides/exporting-to-engines.md) and [Godot](../guides/godot.md).

## 4. Make a palette-swapped variant

```bash
mode8 recolor my-platformer/assets/hero/frames --out-dir my-platformer/exports/hero_bone \
  --target-palette nes_bone_knight
```

```text
{"ok": true, "out_dir": "my-platformer/exports/hero_bone", "files": [...], "count": 9, "mode": "auto", ...,
 "mapping": {"#fcf8e8": "#f4ecd4", "#101834": "#2c304c", "#e03028": "#d83c30", "#3cbcfc": "#c4b89c"},
 "unmapped_colors": [], "off_palette_pixels": 0}
```

All nine frames are remapped onto a new palette, darkest color to darkest and lightest to lightest, so shadows stay dark and highlights stay light. The shapes stay pixel-identical, because nothing is regenerated. See [palette swaps](../guides/palette-swaps.md).

## 5. Verify the animation

`mode8 verify` lints a whole folder at once, including its subfolders. Add `--check-anim` to measure foot-line drift and bounding-box jitter between the frames of each animation folder:

```bash
$ mode8 verify --assets-dir my-platformer/assets/hero --palette nes_master_gothic
{"ok": true, "assets_checked": 11, "assets_pass": true, "failed_assets": [], "pass": true}

$ mode8 verify --assets-dir my-platformer/assets/hero --palette nes_master_gothic --check-anim
{"ok": true, "assets_checked": 11, "assets_pass": true, "failed_assets": [], "animations": {"frames": {"frame_count": 9, "reference": "idle", "max_foot_drift_allowed": 2, "max_bbox_jitter_allowed": 4, "max_abs_foot_drift": 0, "max_abs_center_drift": 2.5, "empty_frames": [], "frames": [...], "issues": [],
  "skipped_checks": [{"frame": "hurt", "animation": "hurt", "checks": ["foot_drift", "bbox_height"], "reason": "'hurt' leaves the ground on purpose; only horizontal drift is checked"}, {"frame": "jump", ...}],
  "pass": true}}, "animation_pass": true, "pass": true}
```

Eleven files pass lint: the master, the draft and the nine frames in `frames/`. The animation check passes too. Grounded frames (idle, walk, attack) are compared with the idle frame's feet. The `jump` and `hurt` frames leave the ground on purpose, so they are checked for horizontal drift only, and `skipped_checks` says so. When a check does fail, the command exits `1`, which always means "the command ran, but a check failed": read the `issues`, fix the art, run it again. [Animation](../guides/animation.md) covers this check in depth.

## 6. Make new art without a GPU

A pose draft, a deterministic tile and a VFX strip, all in the project palette:

```bash
$ mode8 draft slime --palette nes_master_gothic --out my-platformer/drafts/blob.png
{"ok": true, "out": "my-platformer/drafts/blob.png", "archetype": "slime", "size": [24, 20]}

$ mode8 tile sword --palette nes_master_gothic --out my-platformer/drafts/sword.png
{"ok": true, "out": "my-platformer/drafts/sword.png", "files": ["my-platformer/drafts/sword.png"], "kind": "sword", "size": [26, 9], "animated": false, "frames": 1}
```

```bash
mode8 fx --kinds explosion --palette nes_master_gothic --size 32x32 --out-dir my-platformer/exports/fx \
  --sheet my-platformer/exports/fx/explosion_sheet.png
```

```text
{"ok": true, "kinds": ["explosion"], "out_dir": "my-platformer/exports/fx", ..., "frame_count": 6, "files": ["my-platformer/exports/fx/explosion_00.png", ...]}
```

The `--sheet` option writes a zoomed contact sheet so you can eyeball the result:

![Six explosion frames from mode8 fx, shown on the contact sheet written by --sheet](../images/quickstart-offline/explosion-sheet.png)

## 7. Open it in the Studio

If you installed the `studio` extra:

```bash
mode8 studio ./my-platformer
```

Your browser opens on a local pixel editor showing every asset. Painting, layers, palettes, lint, animation and export all work offline. Only the AI pane needs ComfyUI. Tour it in [the Studio guide](../guides/studio.md).

> [!TIP]
> Nothing you did here needed a network connection. When you are ready for AI generation, continue with [Set up ComfyUI](comfyui-setup.md), then [Your first project](first-project.md).

## See also

- [Starter templates](starter-templates.md)
- [Projects](../concepts/projects.md): what is inside `my-platformer/`
- [The Studio](../guides/studio.md)
- [Output envelope](../reference/output-envelope.md): `ok`, `pass` and exit codes
