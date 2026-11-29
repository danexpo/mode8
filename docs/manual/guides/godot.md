---
title: Godot 4 Scenes
summary: Export a playable Godot 4 character scene with a shared feet pivot, body collision, an attack hitbox driven by an AnimationPlayer, and normal and emission atlases for 2D lighting.
order: 140
---

# Godot 4 Scenes

Godot 4 is Mode 8's home engine. Besides the plain `SpriteFrames` resource, `mode8 export` can write a **playable character scene**: an `AnimatedSprite2D` on a shared feet pivot, a body collision shape, and an attack hitbox that switches on only during the frames that actually strike. It can also write **normal and emission atlases** with ready resources for 2D lighting. Pivots, hurtboxes and hitboxes are all measured from your pixels, so you never type a rectangle by hand.

The examples run inside the platformer starter project (`mode8 init my-game --template platformer`).

## A playable scene

Add `godot_scene` to the formats:

```bash
$ mode8 export assets/hero/frames --out-dir exports/godot --name hero --formats atlas,godot,godot_scene --animations assets/hero/master.m8.json --facing right
{"ok": true, "name": "hero", "out_dir": "exports/godot", "formats": ["atlas", "godot", "godot_scene"], "frame_count": 9, ..., "files": ["exports/godot/hero_atlas.png", "exports/godot/hero.tres", "exports/godot/hero.tscn", "exports/godot/hero_atlas.json"], ..., "godot_scene": {"tscn": "exports/godot/hero.tscn", "pivot": [18, 36], "hitbox_frames": ["attack"], "boxes": {"pivot": [18, 36], "frame_size": [32, 36], "collision_polygon": [[11, 0], [20, 2], [32, 16], [26, 35], [25, 36], [9, 36], [8, 35], [5, 4]], "hitbox_frames": ["attack"], "frames": {"windup": {"hurtbox": {"x": 4, "y": 1, "w": 24, "h": 34}, "hitbox": null}, "attack": {"hurtbox": {"x": 3, "y": 2, "w": 28, "h": 33}, "hitbox": {"x": 20, "y": 8, "w": 12, "h": 16}}, ..., "idle": {"hurtbox": {"x": 6, "y": 1, "w": 25, "h": 34}, "hitbox": null}, ...}}}}
```

`hero.tscn` contains:

| Node | Type | What it does |
|---|---|---|
| `hero` | `CharacterBody2D` | The root, placed at the character's feet |
| `AnimatedSprite2D` | `AnimatedSprite2D` | Plays `hero.tres`, offset so the feet pivot sits on the root; nearest filtering |
| `CollisionShape2D` | `CollisionShape2D` | The body shape: the `idle` frame's hurtbox, extended down to its lowest opaque row so it stands on the floor at the feet |
| `Hitbox` / `CollisionShape2D` | `Area2D` | The attack hitbox, disabled by default |
| `AnimationPlayer` | `AnimationPlayer` | A `RESET` animation plus one animation per attack, which switches the sprite animation and enables the hitbox only on the striking frames |

Because every animation shares the one pivot, switching from `walk` to `attack` never makes the feet slide.

### Which frames hit?

A hitbox is placed on frames whose names start with an active-strike word: `attack`, `fire`, `cast`, `flare`, `slash` or `strike`. A `windup` frame never gets one. Here only `attack` qualifies, so in the scene's `attack` animation the hitbox is enabled for the second frame and disabled again at the end.

Without a part map, the hitbox is a leading-edge strike box: the front 40% of the sprite over the upper body, pushed 2px forward. Tell the exporter which way the sprite faces with `--facing left|right`. With a part map it comes from the weapon parts (see below).

### Use it

Copy the export into your project and instance the scene. Play attacks through the `AnimationPlayer` so the hitbox follows the frames; play everything else on the sprite:

```gdscript
var hero = load("res://assets/hero.tscn").instantiate()
add_child(hero)
hero.get_node("AnimatedSprite2D").play("walk")
hero.get_node("AnimationPlayer").play("attack")  # sprite + hitbox together
```

If you only want the sprite, load the `SpriteFrames` directly:

```gdscript
$AnimatedSprite2D.sprite_frames = load("res://assets/hero.tres")
$AnimatedSprite2D.play("walk")
```

### Per-frame boxes in the atlas JSON

When `atlas` is in the same export, `<name>_atlas.json` also carries a `boxes` section: the pivot, a collision polygon, and a hurtbox and hitbox for **every** frame. Use it if you want frame-accurate hurtboxes in Godot or any other engine.

## Sharper boxes with a part map

A part map (see [Animation](animation.md)) tells the exporter which pixels are body and which are weapon. Hurtboxes then bound only the body, head and torso parts, so a sword swinging out in front doesn't count as something you can hit, and hitboxes come from the weapon parts (`front_limb`, `weapon`, `sword`, `cannon` and similar names in the part legend). Pass the map together with the master it was painted on:

```bash
mode8 export assets/hero/frames --out-dir exports/godot_full --name hero \
  --formats atlas,godot,godot_scene,normal,emission \
  --parts parts/hero_parts.png --master assets/hero/master.png \
  --animations assets/hero/master.m8.json \
  --emissive-exclude '#e03028' --godot-res-prefix res://art/hero
```

With the map, the `idle` hurtbox shrinks from 25x34 to the torso and head (18x25), and the attack hitbox becomes the 10x9 area around the front arm and sword. The scene's body shape keeps the hurtbox's width but still reaches the feet (18x36).

## Lit sprites: normal and emission atlases

The same command added `normal` and `emission`:

![The hero atlas, its normal-map atlas and its emission atlas, side by side at 3x](../images/godot/hero-lighting-atlases.png)

| Format | Files | What they are |
|---|---|---|
| `normal` | `hero_atlas_n.png`, `hero_lit.tres` | A normal-map atlas aligned pixel for pixel with the sprite atlas, and a `CanvasTexture` that pairs the two with nearest filtering, so 2D lights shade the sprite in crisp bands |
| `emission` | `hero_atlas_e.png`, `hero_emission.gdshader`, `hero_emission.tres` | An emission atlas of the glowing pixels, an additive, unshaded `canvas_item` shader, and a ready `ShaderMaterial` |

The emission shader reads the emission atlas at the sprite's own UVs and adds it on top, so put the material on a second sprite that plays the same frames above the first. Its `glow_strength` parameter (default 1.2) sets the brightness.

`--emissive` chooses what glows, and the default `auto` lights about 47% of this hero's atlas because it is all bright red and blue. That's why the command above passes `--emissive-exclude '#e03028'` to keep the cloak dark, bringing coverage down to 21% with no warning. `--bevel`, `--strength` and `--levels` shape the normals. All of these work the same way as on `mode8 maps`; see [Lighting Maps](lighting-maps.md).

## res:// paths

`.tres` and `.tscn` files refer to each other and to their textures by `res://` path. `--godot-res-prefix` sets the folder those paths use (default `res://assets`). Either copy the export into that folder of your Godot project, or pass the folder where the files will really live, as the command above does with `res://art/hero`:

```text
[ext_resource type="Texture2D" path="res://art/hero/hero_atlas.png" id="1_atlas"]
```

Studio's Export pane always uses the default `res://assets`.

## Other Godot exports

- Tile sets: `mode8 autotile` writes a `TileSet` with terrain peering bits. See [Tiles and Autotiles](tiles-and-autotiles.md).
- UI: `mode8 ui` writes `StyleBoxTexture` resources and a `Theme`. See [UI Kits](ui-kits.md).
- Fonts: Godot imports the `.fnt` from `mode8 font` as a `FontFile`. See [Bitmap Fonts](bitmap-fonts.md).
- Palette swaps: `mode8 recolor --shader` writes a palette-swap shader and material. See [Palette Swaps](palette-swaps.md).

## See also

- [Exporting to Game Engines](exporting-to-engines.md): the shared atlas and every other engine
- [Lighting Maps](lighting-maps.md): emission presets and normal-map options
- [Animation](animation.md): part maps and frame names
- [Engine Formats](../reference/engine-formats.md)
