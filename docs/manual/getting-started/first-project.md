---
title: Your First Project
summary: Build a knight hero end to end, from an empty project through draft, generation, animation, checks and engine export.
order: 40
---

# Your First Project

This walkthrough takes one character all the way through the Mode 8 pipeline: create a project, sketch a pose draft, generate a master sprite from it, animate the master without any "boiling", check the result, and export it for Godot. At the end you bring the hero into the Studio.

Only one step (generation) needs ComfyUI. If you have not set it up yet, there is a CPU-only stand-in so you can follow along anyway.

```text
init  ->  draft  ->  gen  ->  parts + anim  ->  lint / verify  ->  export  ->  import + studio
 CPU       CPU      ComfyUI       CPU               CPU              CPU          CPU
```

## 1. Create the project

```bash
$ mode8 init ./my-game
{"ok": true, "project_root": ".../my-game", "created": true, "config": {"name": "my-game", "version": 1, "default_palette": "nes_crimson_hero", "default_size": [32, 36], "comfy_url": "http://127.0.0.1:8188"}}
$ cd my-game
```

`mode8 init` writes `mode8.toml` plus the `assets/`, `palettes/` and `.mode8/` folders. [Projects](../concepts/projects.md) explains each one. All the commands below run from inside `my-game/`.

Check the backend while you are here. Exit `1` with `"pass": false` just means ComfyUI is not reachable yet:

```bash
$ mode8 doctor --preset kleinedit
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:8188", "presets": {"kleinedit": false}, ...}
```

## 2. Sketch a pose draft

Never ask diffusion to invent a character from text alone: facing, scale and silhouette come out different every time. Start from a 1x pose draft instead. It locks those down before any AI runs.

```bash
$ mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
{"ok": true, "out": "drafts/hero.png", "archetype": "knight_right", "size": [32, 36]}
```

![The knight_right pose draft in the nes_crimson_hero palette, enlarged 8x](../images/first-project/hero-draft.png)

`knight_right` is one of 20 built-in archetypes. The draft is colored from your palette and sized for its [art type](../concepts/art-types.md) (32x36 for side-view sprites). [Drafts, rigs and parts](../concepts/drafts-rigs-and-parts.md) lists them all.

## 3. Generate the master sprite

This step needs a running ComfyUI with the `kleinedit` models (see [Set up ComfyUI](comfyui-setup.md)):

```bash
mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --preset kleinedit \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --size 32x36 --n 3 --outline-black \
  --keep-candidates shots/hero_candidates \
  --sheet shots/hero_sheet.png \
  --out sprites/hero.png
```

What the flags do:

- `--draft` guides the render with your pose, so the result faces the right way at the right scale.
- `--n 3` renders three candidates. Mode 8 lints each one and saves the best to `--out`. Keep them all with `--keep-candidates`, and compare them on the zoomed `--sheet`.
- `--palette` snaps every pixel to the locked palette (after keying the background, so no magenta halos).
- `--outline-black` adds the crisp 1px `#000000` outer outline.

The report has a top-level `pass`. If no candidate passes lint, the command still writes the best one and exits `1`, so look at the sheet and decide.

> [!NOTE]
> **No ComfyUI yet?** Use the draft as a stand-in master so the rest of the walkthrough runs on the CPU:
>
> `mkdir -p sprites && cp drafts/hero.png sprites/hero.png`
>
> Every output shown below on this page was made that way. With a real generated master the steps and commands are identical. Only the pixels get better.

Lint the master against its draft and palette:

```bash
$ mode8 lint sprites/hero.png --size 32x36 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
{"ok": true, "file": "sprites/hero.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 365, "colors": 4, "components": 1, "interior_black_pixels": 0, "draft_iou": 1.0, "draft_iou_mirrored": 0.502}}
```

`draft_iou` measures how well the silhouette still matches the draft (lint fails below `--min-iou`, default 0.6). `draft_iou_mirrored` is much lower, which confirms the sprite faces the same way as the draft. (The stand-in scores a perfect 1.0, of course.)

## 4. Animate without boiling

Diffusing every frame separately makes faces and colors flicker ("boiling"). Mode 8 instead moves the pixels of your one approved master. First paint a part map, which labels each pixel as head, torso, a leg and so on:

```bash
$ mode8 parts sprites/hero.png --rig humanoid --out parts/hero_parts.png --overlay shots/hero_parts_overlay.png
{"ok": true, "parts_map": "parts/hero_parts.png", "legend": "parts/hero_parts.json", "part_ids": [1, 2, 3, 4, 5, 6], "overlay": "shots/hero_parts_overlay.png"}
```

![The colorized part overlay: head, torso, back, front limb and two legs, enlarged 8x](../images/first-project/hero-parts-overlay.png)

Then let the `humanoid` rig move those parts:

```bash
mode8 anim sprites/hero.png --rig humanoid --parts parts/hero_parts.png \
  --facing right --out-dir frames/hero --prefix hero --sheet shots/hero_anims.png
```

```text
{"ok": true, "master": "sprites/hero.png", "parts": "parts/hero_parts.png", "rig": "humanoid",
 "frames": ["frames/hero/hero_idle.png", "frames/hero/hero_walk_0.png", ..., "frames/hero/hero_hurt.png"],
 "frame_names": ["idle", "walk_0", "walk_1", "walk_2", "walk_3", "jump", "windup", "attack", "hurt"],
 "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}, ...},
 "size": [32, 36], "timing_sidecar": "frames/hero/hero.anim.json", "sheet": "shots/hero_anims.png"}
```

Nine frames in five animations, in well under a second. Next to the frames, `mode8 anim` writes a small timing sidecar, `frames/hero/hero.anim.json`, recording each animation's frames, fps and loop flag. `mode8 export` and `mode8 import` read it later, so the rig's timing (a one-shot attack at 10 fps, for example) travels with the PNGs. The contact sheet shows the frames grouped by animation:

![The animation contact sheet from mode8 anim: idle, four walk frames, jump, windup, attack and hurt](../images/first-project/hero-anims.png)

Not happy with a frame? You can fix it by hand without losing the fix when you re-rig: that is what per-frame overrides are for. See [animation](../guides/animation.md).

## 5. Check the frames

Lint every frame against the palette, and measure animation stability in the same run. Point `--assets-dir` at `frames/`: verify walks its subfolders, and treats each folder of two or more frames (here `frames/hero/`) as one animation.

```bash
$ mode8 verify --assets-dir frames --palette nes_crimson_hero --check-anim
{"ok": true, "assets_checked": 9, "assets_pass": true, "failed_assets": [], "animations": {"hero": {"frame_count": 9, "reference": "hero_idle", "max_foot_drift_allowed": 2, "max_bbox_jitter_allowed": 4, "max_abs_foot_drift": 0, "max_abs_center_drift": 2.0, "empty_frames": [], "frames": [...], "issues": [],
 "skipped_checks": [{"frame": "hero_hurt", "animation": "hero_hurt", "checks": ["foot_drift", "bbox_height"], "reason": "'hero_hurt' leaves the ground on purpose; only horizontal drift is checked"}, {"frame": "hero_jump", ...}], "pass": true}}, "animation_pass": true, "pass": true}
```

All nine frames pass lint, and the animation is stable: every grounded frame keeps its feet on the idle frame's foot line (`max_abs_foot_drift: 0`). The jump and hurt frames leave the ground on purpose, so the check marks them `airborne` and only measures their horizontal drift. `skipped_checks` lists exactly what it left out, so nothing is skipped silently.

> [!TIP]
> If you point `--check-anim` at a folder that has no animation in it, for example `--assets-dir frames/hero` where the frames sit loose, verify refuses with an `InputError` (exit `2`) instead of passing an empty check. Its message suggests the fix: point at the parent folder, or add `--include-root` to treat the loose PNGs as one animation.

## 6. Export for Godot

```bash
mode8 export frames/hero --out-dir exports/hero --name hero \
  --formats atlas,godot,gif,godot_scene \
  --parts parts/hero_parts.png --master sprites/hero.png --facing right
```

```text
"files": ["exports/hero/hero_atlas.png", "exports/hero/hero.tres", "exports/hero/hero.tscn", "exports/hero/hero_atlas.json", "exports/hero/hero.gif"]
"godot_scene": {"tscn": "exports/hero/hero.tscn", "pivot": [18, 35], "hitbox_frames": ["attack"], ...}
```

You get a packed atlas with JSON, a Godot 4 `SpriteFrames` resource, a playable `.tscn` scene, and a preview GIF:

![The exported preview GIF cycling through all nine frames](../images/first-project/hero.gif)

The scene puts the sprite on one shared feet pivot (here `[18, 35]`), adds hurtboxes derived from the body parts, and enables an attack hitbox only on the `attack` frame. Copy the files to `res://assets/` in your Godot project, or pass `--godot-res-prefix` to match where they will live. [Godot](../guides/godot.md) and [exporting to engines](../guides/exporting-to-engines.md) go further, including PixiJS, Phaser, LÖVE, CSS and Unity.

## 7. Bring the hero into the Studio

So far the hero lives in loose folders, which is perfect for scripts and CI. To edit it in the Studio (or let an agent co-edit it through MCP), import the frames as a project asset:

```bash
$ mode8 import frames/hero --name hero --palette nes_crimson_hero
{"ok": true, "asset": "hero", ..., "source_type": "png_dir", "source": "hero", "palette": "nes_crimson_hero", "palette_created": false, "size": [32, 36], "frame_count": 9, "frames": ["attack", "hurt", "idle", "jump", "walk_0", "walk_1", "walk_2", "walk_3", "windup"], "frames_recorded": true,
 "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, ..., "attack": {"frames": ["windup", "attack"], "fps": 10, "loop": false}, "hurt": {"frames": ["hurt"], "fps": 8, "loop": false}},
 "master_frame": "idle", "fps": 8, "master": "assets/hero/master.png", ...}
```

The import strips the leading `hero_` from each file name, reads the animations and their timing from `hero.anim.json` (attack still at 10 fps), picks `idle` as the master, and records everything in `assets/hero/master.m8.json`. Now open the editor:

```bash
mode8 studio .
```

From here on, re-export straight from the project. `--animations` reads the timing recorded in the asset's sidecar:

```bash
mode8 export assets/hero/frames --out-dir exports/hero --name hero --formats atlas,godot,gif \
  --animations assets/hero/master.m8.json
```

Asset names are unique, so running the same import twice is refused rather than overwriting your asset:

```bash
$ mode8 import frames/hero --name hero --palette nes_crimson_hero
{"ok": false, "error": {"type": "AssetExistsError", "msg": "asset already exists: hero", "asset": "hero", "path": "assets/hero"}}
```

That is an input error (exit `2`): pick another `--name`, or edit the existing asset instead.

## What you built

```text
my-game/
├── mode8.toml
├── drafts/hero.png            pose draft
├── sprites/hero.png           approved master
├── parts/hero_parts.png       part-label map (+ hero_parts.json legend)
├── frames/hero/               nine animation frames + hero.anim.json timing
├── shots/                     contact sheets and overlays for review
├── exports/hero/              atlas, .tres, .tscn, .gif
└── assets/hero/               the imported project asset the Studio edits
```

## See also

- [Starter templates](starter-templates.md): skip the setup with a ready-made genre project
- [Generating sprites](../guides/generating-sprites.md): `gen`, `inpaint`, candidates and art types
- [Animation](../guides/animation.md): rigs, overrides and `--check-anim`
- [Drafts, rigs and parts](../concepts/drafts-rigs-and-parts.md)
- [The Studio](../guides/studio.md)
