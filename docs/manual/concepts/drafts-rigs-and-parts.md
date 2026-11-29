---
title: Drafts, Rigs and Parts
summary: How 1x pose drafts lock a character's shape before generation, and how rigs and painted part maps animate one master without boiling.
order: 40
---

# Drafts, Rigs and Parts

Two ideas carry most of Mode 8's character pipeline. A **draft** fixes a character's pose, scale and facing *before* any AI runs. A **rig** (optionally guided by a painted **part map**) turns one approved master into a whole set of animation frames *after* the AI has run, by moving pixels instead of re-generating them. Together they solve the two classic failures of AI sprites: characters that come out facing the wrong way at a random scale, and animations whose faces and colors "boil" from frame to frame.

```text
draft (pose)  ->  gen (one master)  ->  parts (who is who)  ->  anim (rig moves the parts)
```

## Drafts

A draft is a small, flat, 1x pixel figure in the target size, drawn with four colors of your palette. It is not meant to be pretty. It is a pose for the generator to follow and a silhouette for lint to check against.

```bash
$ mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
{"ok": true, "out": "drafts/hero.png", "archetype": "knight_right", "size": [32, 36]}
```

Mode 8 ships 20 archetypes:

| Family | Archetypes (default size) |
|---|---|
| Side-view people | `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `adventurer_right`, `adventurer_left` (32x36) |
| Side-view beasts | `quadruped_left`, `quadruped_right` (40x28), `boss_quadruped_left`, `boss_quadruped_right` (72x72), `flyer` (24x24), `slime` (24x20) |
| Props | `shrine` (24x40) |
| Top-down, portrait, isometric | `topdown_hero` (32x32), `portrait_bust` (64x64), `isometric_block` (64x64), `isometric_tower` (64x80) |
| Sci-fi | `mech_right`, `mech_left` (48x48), `starfighter` (32x32) |

![Fourteen of the archetype drafts in the default four-color ramp, from humanoid to starfighter](../images/drafts-rigs-and-parts/draft-gallery.png)

Useful options:

- `--palette` colors the draft from your palette: the darkest, two middle and the lightest non-black colors. Without it, a built-in red-and-gold ramp is used (as in the gallery above).
- `--size WxH` scales the pose to another canvas, up to 1024 on each side.

### Why drafts matter

The draft does three jobs:

1. **Guides generation.** `mode8 gen --draft drafts/hero.png` (the `kleinedit` and `zctrl` presets) renders on top of the pose, so the result keeps the draft's scale, silhouette and facing. The `sprite` and `topdown` [art types](art-types.md) refuse to run without one.
2. **Checks the result.** `mode8 lint sprite.png --draft drafts/hero.png` measures silhouette overlap (`draft_iou`) and fails below `--min-iou` (default 0.6). It also compares against the *mirrored* draft and fails with a `facing` error when the sprite matches that better, which catches a character that came out facing the wrong way.
3. **Stays with the asset.** In a project it lives at `assets/<name>/draft.png`, where the Studio shows it as a ghost overlay and its AI pane can "Guide with draft".

## Rigs

A rig is a recipe for animation frames. It cuts the master into parts and, for each frame, shifts or shears each part by a few pixels. Every frame is made from the master's own pixels, so nothing can boil. Then each frame gets a fresh 1px outer outline.

There are seven built-in rigs:

| Rig | Facing | Animations (frames, fps) |
|---|---|---|
| `humanoid` | right | idle (`idle`, 4), walk (`walk_0`..`walk_3`, 8), jump (`jump`, 8, once), attack (`windup`, `attack`, 10, once), hurt (`hurt`, 8, once) |
| `quadruped` | left | idle (`idle`, 4), run (`run_0`..`run_3`, 10) |
| `boss_quadruped` | left | idle (`idle`, `breath`, 2), charge (`charge_0`..`charge_3`, 10), cast (`cast`, 6, once) |
| `flyer` | any | idle (`idle`, `bob`, 3), flare (`flare`, 6, once) |
| `topdown` | any | idle (`idle`, `breath`, 3), walk (`walk_0`..`walk_3`, 8), attack (`windup`, `attack`, 10, once), hurt (`hurt`, 8, once) |
| `mech` | right | idle (`idle`, `breath`, 3), walk (`walk_0`..`walk_3`, 7), fire (`windup`, `fire`, 10, once), hurt (`hurt`, 8, once) |
| `vehicle` | any | idle (`idle`, `hover`, 4), thrust (`thrust_0`, `thrust_1`, 12), bank (`bank_left`, `bank_right`, 8, once) |

"Facing" is the direction the rig was designed for. Pass `--facing left` or `--facing right` to `mode8 anim` to match your sprite. Use `--frames idle,walk` to make only some frames or animations:

```bash
$ mode8 anim hero.png --rig humanoid --facing left --frames idle,walk --out-dir left --prefix hero
{"ok": true, "master": "hero.png", "rig": "humanoid", "rig_file": null, "facing": "left", "size": [32, 36], "frames": ["left/hero_idle.png", "left/hero_walk_0.png", "left/hero_walk_1.png", "left/hero_walk_2.png", "left/hero_walk_3.png"], "frame_names": ["idle", "walk_0", "walk_1", "walk_2", "walk_3"], "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}}, "timing_sidecar": "left/hero.anim.json", "sheet": null}
```

An animation name in `--frames` selects the whole animation. On the `topdown` rig, for example, `--frames idle` makes both `idle` and `breath`; a single frame name such as `walk_2` still works too.

Every run also writes a timing sidecar next to the frames, `<prefix>.anim.json` (reported as `timing_sidecar`). It records each animation's frames, fps and loop flag, and `mode8 export` and `mode8 import` read it, so the rig's timing travels with the PNGs. You can also pass it to `mode8 export --animations`.

### Custom rigs

When no built-in rig fits, write your own JSON rig and pass it with `--rig-file`. Parts are boxes, given as ratios of the master size (or in pixels), and each frame lists the operations that place the parts:

```json
{
  "name": "custom_biped",
  "canonical_facing": "right",
  "fps": 8,
  "parts": {
    "torso": {"box": [0.25, 0.0, 0.75, 0.65]},
    "leg_l": {"box": [0.25, 0.65, 0.50, 1.0], "pivot_y": 0.65},
    "leg_r": {"box": [0.50, 0.65, 0.75, 1.0], "pivot_y": 0.65}
  },
  "frames": {
    "idle":   {"ops": [{"part": "torso"}, {"part": "leg_l"}, {"part": "leg_r"}]},
    "walk_0": {"ops": [{"part": "leg_l", "shear_x": -0.3, "dx": -1},
                       {"part": "leg_r", "shear_x": 0.3, "dx": 1},
                       {"part": "torso"}]}
  }
}
```

```bash
$ mode8 anim hero.png --rig-file biped.json --out-dir frames
{"ok": true, "master": "hero.png", "rig": "custom_biped", "rig_file": "biped.json", "facing": "right", "size": [32, 36], "frames": ["frames/hero_idle.png", "frames/hero_walk_0.png"], "frame_names": ["idle", "walk_0"], "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0"], "fps": 8, "loop": true}}, "timing_sidecar": "frames/hero.anim.json", "sheet": null}
```

Ops are drawn in order (later ones on top). `dx` and `dy` move a part by whole pixels; `shear_x` slants it, measured from `pivot_y`. Frames are grouped into animations by their name prefixes (`walk_0`, `walk_1` → `walk`), or by an optional `animations` map in the rig file. In a project, a custom rig can live with its asset as `rig.json`.

## Part maps

Box-shaped parts are a rough cut: a sword arm might overlap the torso's box. A **part map** labels every pixel of the master with the part it belongs to, so the rig moves exactly the right pixels. It is an indexed PNG (`parts.png`) plus a JSON legend:

```bash
$ mode8 parts drafts/knight_right.png --rig humanoid --out parts/knight_parts.png --overlay shots/knight_parts_overlay.png
{"ok": true, "parts_map": "parts/knight_parts.png", "legend": "parts/knight_parts.json", "part_ids": [1, 2, 3, 4, 5, 6], "overlay": "shots/knight_parts_overlay.png"}
```

| Draft | Part map overlay |
|---|---|
| ![The knight_right draft, enlarged 8x](../images/drafts-rigs-and-parts/knight-draft.png) | ![Its part overlay: head, torso, cape or back, front limb and two legs, each in its own color](../images/drafts-rigs-and-parts/knight-parts-overlay.png) |

For the humanoid rig the six parts are `cape_or_back`, `leg_l`, `leg_r`, `torso`, `head` and `front_limb`. The legend (`knight_parts.json`) maps each id to its part name and overlay color.

`mode8 parts` makes the default map for a rig, and `--propose` instead infers the parts from a 1x draft's colors and bands. Either way the result is a starting point: open it in the Studio's **Parts** tab and repaint any pixel that landed in the wrong part. Then animate with it:

```bash
mode8 anim sprites/hero.png --rig humanoid --parts parts/hero_parts.png --facing right --out-dir frames/hero --prefix hero
```

Part maps pay off twice more at export time. `mode8 export --parts ... --master ...` derives Godot hurtboxes from body parts and attack hitboxes from weapon parts, and bevels each part separately for normal maps. See [Godot](../guides/godot.md) and [lighting maps](../guides/lighting-maps.md).

## Fixing frames by hand

A rig gets you 90% of the way. For the last 10%, paint fixes on individual frames as *overrides*: sparse PNGs that store only the pixels you changed. They are composed on top of the rig output and survive every re-rig, so you can change the master, re-rig, and keep your fixes. See [projects](projects.md#sparse-frame-overrides) for the format and [animation](../guides/animation.md) for the workflow.

## A whole cast at once

`mode8 cast` takes a JSON or TOML manifest of characters and runs draft, gen, anim and export for each, using the first member as a style reference for the rest so the cast looks like it belongs together. Validate a manifest without ComfyUI using `--dry-run`:

```json
{
  "palette": "nes_crimson_hero",
  "seed": 7,
  "members": [
    {"name": "knight", "archetype": "knight_right", "prompt": "armored knight with a crimson cloak"},
    {"name": "wolf", "archetype": "quadruped_left", "prompt": "snarling grey wolf"},
    {"name": "bat", "archetype": "flyer", "prompt": "cave bat with leathery wings"}
  ]
}
```

```bash
$ mode8 cast cast.json --out-dir exports/cast --dry-run
{"ok": true, "out_dir": "exports/cast", "palette": ".../nes_crimson_hero.gpl", "preset": "kleinedit", "style_ref": null, "anchor": "knight", "outline_black": true, "jobs": [
  {"name": "knight", ..., "draft": "exports/cast/knight/knight_draft.png", "out": "exports/cast/knight/knight.png", "seed": 7, "n": 3, "rig": "humanoid", "facing": "right", "export": ["atlas", "godot", "gif"], "anchor": true, "ref": null},
  {"name": "wolf", ..., "seed": 1007, "rig": "quadruped", "facing": "left", ..., "anchor": false, "ref": "exports/cast/knight/knight.png"},
  ...], "dry_run": true, "pass": true}
```

The plan shows each member's rig and facing, picked from its archetype, and that every member after the anchor uses the knight as its `ref`. Drop `--dry-run` to render (needs ComfyUI); `--style-ref` sets the style reference to an existing approved sprite instead. See [generating sprites](../guides/generating-sprites.md).

## See also

- [Your first project](../getting-started/first-project.md): draft, parts and anim in one flow
- [Animation](../guides/animation.md): rigs, overrides and `--check-anim`
- [Generating sprites](../guides/generating-sprites.md)
- [Art types](art-types.md)
