# Mode 8 — End-to-End Recipes

Every command prints one JSON object when piped (`--json` on a terminal).

---

## 1. New Character (Draft → 2-Pass Gen → Parts → Boil-Free Anim → Verify → Export)

```bash
# 1. Shaded pose blockout (64x72)
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png

# 2. Local ComfyUI 2-pass repaint (describe subject only)
mode8 gen "armored knight in a crimson cloak with kite shield and sword" \
  --art-type sprite --draft drafts/hero.png --palette nes_crimson_hero \
  --n 4 --keep-candidates shots/cands --sheet shots/hero_cands.png \
  --out assets/hero.png

# 3. Lint (measured quality gates + advisory craft checks)
mode8 lint assets/hero.png --art-type sprite --draft drafts/hero.png \
  --palette nes_crimson_hero --check-interior-black --quality

# 4. Part map + boil-free animation frames (writes assets/hero/hero.anim.json with durations & stride_px)
mode8 parts assets/hero.png --rig humanoid --out parts/hero_parts.png
mode8 anim assets/hero.png --rig humanoid --parts parts/hero_parts.png \
  --facing right --out-dir assets/hero --prefix hero --sheet shots/hero_anim.png

# 5. Verify animation stability
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --check-anim --include-root

# 6. Export atlas, Godot 4 SpriteFrames + playable scene, and preview GIFs
mode8 export assets/hero --out-dir exports/hero --name hero \
  --formats atlas,godot,godot_scene,gif \
  --parts parts/hero_parts.png --master assets/hero.png --facing right
```

---

## 2. Slime / Deforming Enemy (`blob` Rig)

```bash
mode8 draft slime --palette snes_16bit_overworld --out drafts/slime.png
mode8 gen "translucent forest green slime with bright eyes" \
  --art-type sprite --draft drafts/slime.png --palette snes_16bit_overworld \
  --out assets/slime.png
mode8 anim assets/slime.png --rig blob --out-dir assets/slime --prefix slime
mode8 verify --assets-dir assets/slime --palette snes_16bit_overworld --check-anim --include-root
mode8 export assets/slime --out-dir exports/slime --name slime --formats atlas,godot,godot_scene,gif
```

`verify --check-anim` detects the deforming `blob` rig from `slime.anim.json` and skips bbox-size jitter while still checking foot placement and center stability.

---

## 3. Tiles, Props, Contact Shadows, Autotiles & Transitions (CPU Only)

```bash
# Weighted seamless terrain variants (calm / light / feature)
mode8 tile grass --palette snes_16bit_overworld --size 32x32 --variants 3 --out assets/grass.png

# Prop outlined in palette's darkest color + contact-shadow decal (torch_shadow.png)
mode8 tile torch --palette nes_master_gothic --shadow --out assets/torch.png
# Pass --outline-black if you explicitly want a #000000 contour

# Blob-47 autotile with 8 weighted interior variants, Godot TileSet (physics) + Tiled TSX
mode8 autotile grass --palette snes_16bit_overworld --layout blob47 \
  --style grass --out-dir exports/terrain

# Two-terrain transition set (grass_dirt, grass_water, or dirt_water)
mode8 autotile grass_water --palette snes_16bit_overworld --out-dir exports/shore
```

---

## 4. 9-Slice UI Kit + Kerned Latin-1 Pixel Font (CPU Only)

```bash
# Full UI kit (dialog, panel, button, slot_frame, health_bar, checkbox, slider, tab, tooltip, cursor)
# Darkest-palette outline by default; pass --outline-black for #000000 or --studs for bevel corner plates
mode8 ui --kinds all --palette nes_master_gothic --style bevel \
  --materials body=stone,accent=gold --preview shots/ui_preview.png --out-dir exports/ui

# Re-export a hand-edited panel without changing its pixels
mode8 ui --kinds panel --source exports/ui/ui_panel.png --margins 4,4,4,4 --out-dir exports/ui_edit

# 191-glyph Latin-1 kerned BMFont (use --charset ascii --no-kern for 95 unkerned ASCII)
mode8 font --out-dir exports/font --name pixel --color '#f8f8f8' --outline '#101834' --scale 2
```

---

## 5. Matching Inventory Icon Set & Standalone VFX

```bash
# Local ComfyUI: matching set of up to 16 icons in one style
mode8 icons "iron sword" "health potion" "brass key" "oak shield" \
  --palette vibrant_16 --out-dir assets/icons --sheet shots/icons.png

# CPU deterministic VFX (8 frames default for standalone, writes fx.anim.json)
mode8 fx --kinds explosion,sparkle,dust_puff,heal,pickup \
  --palette nes_flame_prop --size 32x32 --out-dir assets/fx --sheet shots/fx.png

# Sprite-derived VFX (6 frames default)
mode8 fx --kinds hitflash,dissolve,afterimage \
  --source assets/hero.png --palette nes_crimson_hero --out-dir assets/hero_fx
```

---

## 6. Multi-Engine Export & Project Asset Shortcut

Inside a `mode8.toml` project, `mode8 export ASSET` reads the asset's frames, recorded timing sidecar (`durations`, `stride_px`), and edited `boxes.json` automatically:

```bash
# Inside a starter or mode8.toml project
mode8 export hero

# Multi-engine pack from a frame directory (extrude tiles/sprites, POT atlas)
mode8 export assets/hero --out-dir exports/web --name hero \
  --formats pixi,phaser,love2d,css,indexed \
  --palette nes_crimson_hero --extrude 1 --power-of-two

# Unity (experimental: .meta + AnimationClips + AnimatorController)
mode8 export assets/hero --out-dir exports/unity --name hero \
  --formats unity --pixels-per-unit 16 --guid-namespace my-game
```

---

## 7. Godot 4 2D Lighting Maps (Normal + Emission)

```bash
# Export lit SpriteFrames + CanvasTexture + emission shader together
mode8 export assets/hero --out-dir exports/hero_lit --name hero \
  --formats atlas,godot,godot_scene,normal,emission \
  --parts parts/hero_parts.png --master assets/hero.png --facing right \
  --bevel auto --relief 2.0 --emissive auto

# Standalone per-sprite _n.png and _e.png (emission auto glows light sources only; use flame or neon for overrides)
mode8 maps assets/torch.png --out-dir exports/torch_maps --emissive flame
```

---

## 8. Deterministic Palette Swaps & Godot Runtime Swap Shader

```bash
# Material-aware PNG recolor (steel stays steel across bundled palettes)
mode8 recolor assets/hero --out-dir exports/hero_bone --target-palette nes_bone_knight

# Godot 4 lookup texture + palette_swap.gdshader + ShaderMaterial (switch via variant_index)
mode8 recolor assets/hero --out-dir exports/hero_swap --name hero --shader \
  --variants bone=nes_bone_knight,ember=nes_ember_beast
```
