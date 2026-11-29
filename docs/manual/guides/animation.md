---
title: Animation
summary: Build zero-boiling walk, attack and idle frames from one master sprite with mode8 anim, drive them with built-in rigs, part maps or your own rig file, and check them with verify --check-anim.
order: 40
---

# Animation

Ask a diffusion model for eight walk frames and you get eight slightly different heroes: the face shifts, the cloak changes color, the helmet grows a horn. Pixel artists call that *boiling*. Mode 8 avoids it entirely. You approve **one** master sprite, and `mode8 anim` builds every frame by moving pieces of those exact pixels: legs swing, the torso bobs, a weapon arm reaches. Nothing is redrawn, so nothing boils. It all runs on the CPU in well under a second.

## Animate a master in one command

Every example on this page runs inside a starter project, so you have a finished hero to work with:

```bash
mode8 init my-game --template platformer
cd my-game
```

Pick the rig that matches the body plan, and give the frames a `--prefix` and an `--out-dir`:

```bash
$ mode8 anim assets/hero/master.png --rig humanoid --facing right --out-dir anim/hero --prefix hero --sheet shots/hero_anim.png
{"ok": true, "master": "assets/hero/master.png", "rig": "humanoid", "rig_file": null, "facing": "right", "size": [32, 36], "frames": ["anim/hero/hero_idle.png", "anim/hero/hero_walk_0.png", ..., "anim/hero/hero_hurt.png"], "frame_names": ["idle", "walk_0", "walk_1", "walk_2", "walk_3", "jump", "windup", "attack", "hurt"], "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}, "jump": {"frames": ["jump"], "fps": 8, "loop": false}, "attack": {"frames": ["windup", "attack"], "fps": 10, "loop": false}, "hurt": {"frames": ["hurt"], "fps": 8, "loop": false}}, "timing_sidecar": "anim/hero/hero.anim.json", "sheet": "shots/hero_anim.png"}
```

Files are named `<prefix>_<frame>.png`. Leave out `--prefix` and the master's file name is used, which in a project means `master_idle.png`, `master_walk_0.png` and so on, so it is worth setting.

Next to the frames, `anim` writes a timing sidecar, `<prefix>.anim.json` (reported as `timing_sidecar`), with each animation's frames, fps and loop flag. `mode8 export` and `mode8 import` read it automatically when they are given these PNGs, so the 10 fps attack stays a 10 fps attack all the way into your engine.

`--sheet` writes a zoomed contact sheet, grouped by animation, for checking the result by eye:

![Contact sheet from mode8 anim: the knight's idle, four walk frames, jump, windup, attack and hurt, grouped by animation](../images/animation/hero-anim-sheet.png)

Rows wrap after `--sheet-cols` frames (default 12). The report's `animations` map carries the grouping and timing that the exporters use later.

To watch it move, export the walk frames as a GIF:

```bash
$ mode8 export anim/hero/hero_walk_0.png anim/hero/hero_walk_1.png anim/hero/hero_walk_2.png anim/hero/hero_walk_3.png --out-dir exports/preview --name hero_walk --formats gif
{"ok": true, "name": "hero_walk", "out_dir": "exports/preview", "formats": ["gif"], "frame_count": 4, "frames": ["0", "1", "2", "3"], ..., "animations": {"walk": {"frames": ["0", "1", "2", "3"], "fps": 8, "loop": true}}, "timing_sidecar": "anim/hero/hero.anim.json", "files": ["exports/preview/hero_walk.gif"], "gif": {"path": "exports/preview/hero_walk.gif", "fps": 8, "scale": 4, "frames": 4}}
```

![The knight's four-frame walk cycle as an animated GIF at 4x](../images/animation/hero-walk.gif)

## Built-in rigs

A rig knows a body plan and a fixed set of frame names. Those names are a contract: the exporters, the Godot scene builder and the Studio timeline all recognize them.

| `--rig` | Frames | Faces by default |
|---|---|---|
| `humanoid` | `idle`, `walk_0`..`walk_3`, `jump`, `windup`, `attack`, `hurt` | right |
| `quadruped` | `idle`, `run_0`..`run_3` | left |
| `boss_quadruped` | `idle`, `breath`, `charge_0`..`charge_3`, `cast` | left |
| `flyer` | `idle`, `bob`, `flare` | |
| `topdown` | `idle`, `breath`, `walk_0`..`walk_3`, `windup`, `attack`, `hurt` | down (3/4 view) |
| `mech` | `idle`, `breath`, `walk_0`..`walk_3`, `windup`, `fire`, `hurt` | right |
| `vehicle` | `idle`, `hover`, `thrust_0`, `thrust_1`, `bank_left`, `bank_right` | up (top-down) |

`--facing left|right` tells the rig which way *your* master faces. If it differs from the rig's own direction, the rig flips the sprite, animates it and flips it back.

### Only some frames

`--frames` takes frame names or animation names:

```bash
$ mode8 anim assets/hero/master.png --rig humanoid --out-dir scratch/walk_only --frames idle,walk
{"ok": true, ..., "frame_names": ["idle", "walk_0", "walk_1", "walk_2", "walk_3"], "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": true}}, "timing_sidecar": "scratch/walk_only/master.anim.json", "sheet": null}
```

An animation name selects the whole animation. On rigs whose idle loop is `idle` + `breath` (`topdown`, `mech`, `boss_quadruped`), `--frames idle` gives you both frames. Here with the mech from the sci-fi starter (`mode8 init scifi-game --template scifi`, created next to `my-game`):

```bash
$ mode8 anim ../scifi-game/assets/mech/master.png --rig mech --out-dir scratch/mech_idle --frames idle
{"ok": true, "master": "../scifi-game/assets/mech/master.png", "rig": "mech", "rig_file": null, "facing": "right", "size": [48, 48], "frames": ["scratch/mech_idle/master_idle.png", "scratch/mech_idle/master_breath.png"], "frame_names": ["idle", "breath"], "animations": {"idle": {"frames": ["idle", "breath"], "fps": 3, "loop": true}}, "timing_sidecar": "scratch/mech_idle/master.anim.json", "sheet": null}
```

A name the rig doesn't have is an input error that lists the valid choices:

```bash
$ mode8 anim assets/hero/master.png --rig humanoid --out-dir scratch/x --frames idle,run
{"ok": false, "error": {"type": "InputError", "msg": "unknown frame or animation 'run'; frames: idle, walk_0, walk_1, walk_2, walk_3, jump, windup, attack, hurt; animations: idle, walk, jump, attack, hurt", "param": "frames"}}
```

## Sharper motion with a part map

The built-in rigs cut the sprite into proportional bands (head, torso, legs). That works on any sprite, but a band can slice through a cape or a weapon. A **part map** fixes this: an indexed PNG the same size as the master, where each pixel says which body part it belongs to. `mode8 parts` proposes one for you:

```bash
$ mode8 parts assets/hero/master.png --rig humanoid --out parts/hero_parts.png --overlay shots/hero_parts_overlay.png
{"ok": true, "parts_map": "parts/hero_parts.png", "legend": "parts/hero_parts.json", "part_ids": [1, 2, 3, 4, 5, 6], "overlay": "shots/hero_parts_overlay.png"}
```

![The knight master next to its colorized part-map overlay: head, cape, torso, front limb and two legs](../images/animation/parts-overlay.png)

The legend file names each id (`cape_or_back`, `leg_l`, `leg_r`, `torso`, `head`, `front_limb` for this rig). Repaint the map in [Studio](studio.md) or any editor if a part is wrong, then pass it to `anim`:

```bash
mode8 anim assets/hero/master.png --rig humanoid --parts parts/hero_parts.png --facing right --out-dir anim/hero --prefix hero --sheet shots/hero_anim.png
```

Keep part maps in `parts/` and frames in their own folder, so `assets/` only holds art you ship. `mode8 parts --propose` infers parts from a 1x draft by color and bands instead of using the default layout. The same part map later refines hitboxes and normal maps; see [Godot 4 Scenes](godot.md) and [Lighting Maps](lighting-maps.md).

## Your own rig

When no built-in rig fits, describe one in JSON and pass it with `--rig-file`. Each part is a box (as 0..1 ratios of the master size, or pixels), and each frame lists drawing operations: copy a part, optionally shifted by `dx` / `dy` pixels or sheared with `shear_x`. Every frame gets a fresh 1px outline afterwards. This little rig makes the starter's slime squash and hop:

```json
{
  "name": "slime_hop",
  "canonical_facing": "right",
  "fps": 6,
  "parts": {
    "top":  {"box": [0.0, 0.0, 1.0, 0.5]},
    "base": {"box": [0.0, 0.5, 1.0, 1.0]}
  },
  "frames": {
    "idle":  {"ops": [{"part": "base"}, {"part": "top"}]},
    "hop_0": {"ops": [{"part": "base"}, {"part": "top", "dy": 1}]},
    "hop_1": {"ops": [{"part": "base", "dy": -2}, {"part": "top", "dy": -2}]}
  },
  "animations": {
    "idle": {"frames": ["idle"], "fps": 4, "loop": true},
    "hop": {"frames": ["hop_0", "hop_1"], "fps": 6, "loop": true}
  }
}
```

```bash
$ mode8 anim assets/slime/master.png --rig-file rigs/slime_hop.json --out-dir anim/slime --prefix slime
{"ok": true, "master": "assets/slime/master.png", "rig": "slime_hop", "rig_file": "rigs/slime_hop.json", "facing": "right", "size": [24, 20], "frames": ["anim/slime/slime_idle.png", "anim/slime/slime_hop_0.png", "anim/slime/slime_hop_1.png"], "frame_names": ["idle", "hop_0", "hop_1"], "animations": {"idle": {"frames": ["idle"], "fps": 4, "loop": true}, "hop": {"frames": ["hop_0", "hop_1"], "fps": 6, "loop": true}}, "timing_sidecar": "anim/slime/slime.anim.json", "sheet": null}
```

![The slime's idle, squash and hop frames from the custom rig, at 6x](../images/animation/slime-hop.png)

Later operations draw over earlier ones. Without an `animations` map, frames are grouped by their name prefix (`hop_0`, `hop_1` become `hop`).

## Check frame stability with verify --check-anim

Eyes are the final judge, but `mode8 verify --check-anim` catches the classic mistakes in numbers: feet that slide off the ground line, and a bounding box that jumps around between frames. It treats every folder holding two or more PNGs as one animation, so point it at the folder *above* your frame folders:

```bash
$ mode8 verify --assets-dir anim --check-anim
{"ok": true, "assets_checked": 12, "assets_pass": true, "failed_assets": [], "animations": {"hero": {"frame_count": 9, "reference": "hero_idle", "max_foot_drift_allowed": 2, "max_bbox_jitter_allowed": 4, "max_abs_foot_drift": 0, "max_abs_center_drift": 2.0, "empty_frames": [], "frames": [...], "issues": [], "skipped_checks": [{"frame": "hero_hurt", "animation": "hero_hurt", "checks": ["foot_drift", "bbox_height"], "reason": "'hero_hurt' leaves the ground on purpose; only horizontal drift is checked"}, {"frame": "hero_jump", "animation": "hero_jump", "checks": ["foot_drift", "bbox_height"], "reason": "'hero_jump' leaves the ground on purpose; only horizontal drift is checked"}], "pass": true}, "slime": {"frame_count": 3, "reference": "slime_idle", ..., "issues": [], "skipped_checks": [], "pass": true}}, "animation_pass": true, "pass": true}
```

Each frame row reports its bounding box, `foot_y`, `foot_drift_y`, `center_drift_x`, its `anchor` and a `suggested_offset` that would re-plant it on the reference. The reference is the frame named `idle` (or ending in `_idle`), otherwise the first frame. The tolerances are `--max-foot-drift` (default 2 px) and `--max-bbox-jitter` (default 4 px).

### Grounded and airborne frames

Walks and attacks keep their feet on the ground, so they are `grounded`: their feet must stay on the idle foot line. Frames from animations that leave the ground on purpose (`jump`, `fall`, `hurt`, `hit` and `knockback`, also with a prefix such as `hero_jump`) are `airborne`: only their horizontal drift is checked, and the vertical checks they skip are listed under `skipped_checks` with the reason. That is why the hero's `jump` frame, 3 px off the ground, still passes.

A grounded frame that drifts is a real problem. Here one walk frame was nudged 3 px up by hand:

```bash
$ mode8 verify --assets-dir scratch/drift --check-anim
{"ok": true, "assets_checked": 9, "assets_pass": true, "failed_assets": [], "animations": {"hero": {"frame_count": 9, "reference": "hero_idle", ..., "max_abs_foot_drift": 3, ..., "issues": [{"frame": "hero_walk_2", "kind": "foot_drift", "value": -3, "msg": "foot line drifts -3px (max 2); shift by [0, 3]"}], ..., "pass": false}}, "animation_pass": false, "pass": false}
```

The command exits `1`, and the message tells you the exact shift that puts the frame back.

### Pointing it at the right folder

PNGs sitting directly in `--assets-dir` are not treated as an animation unless you say so. With nothing to compare, `verify` refuses to pass quietly and tells you what to do instead:

```bash
$ mode8 verify --assets-dir anim/hero --check-anim
{"ok": false, "error": {"type": "InputError", "msg": "check_anim found no animation to compare under anim/hero (an animation is a folder of 2+ PNG frames, e.g. assets/<name>/frames): pass include_root (--include-root) to check its 9 loose PNGs as one animation, or point assets_dir at the folder that holds the frame folders", "param": "include_root", "path": "anim/hero"}}
```

Either point at the parent folder as above, or add `--include-root` to check the loose PNGs as one animation.

To leave frames out of the check, use `--exclude` with file-name or relative-path patterns. Excluded files are listed under `excluded`:

```bash
$ mode8 verify --assets-dir assets/hero --check-anim --exclude 'jump.png,hurt.png'
{"ok": true, "assets_checked": 9, "assets_pass": true, "failed_assets": [], "excluded": ["frames/hurt.png", "frames/jump.png"], "animations": {"frames": {"frame_count": 7, "reference": "idle", ..., "issues": [], "skipped_checks": [], "pass": true}}, "animation_pass": true, "pass": true}
```

> [!NOTE]
> `anim` re-inks a 1px outline around every moved part, and where parts overlap that can leave pure-black pixels *inside* the body. `mode8 verify --assets-dir anim --palette nes_master_gothic --check-interior-black` flags them, and `mode8 lint --fix --check-interior-black` repairs a frame; see [Quality Checks](quality-checks.md).

## See also

- [Drafts, Rigs and Parts](../concepts/drafts-rigs-and-parts.md): how the pieces fit together
- [Exporting to Game Engines](exporting-to-engines.md): pack the frames for your engine
- [Godot 4 Scenes](godot.md): hitboxes and a playable scene from the same frames
- [Visual Effects](vfx.md): hit flashes and dissolves from the same master
- [Quality Checks](quality-checks.md): lint and verify in depth
