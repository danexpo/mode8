---
name: mode8
description: Offline, agent-first pixel-art and zero-boiling sprite animation pipeline using draft-guided local diffusion (ComfyUI + FLUX.2 Klein 4B / Z-Image-Turbo), pixel-locked part articulation, deterministic 8-bit tiles/props/HUD icons, and quantitative sprite linting.
---

# Mode 8 - Agent Pixel-Art Pipeline

Use `mode8` whenever creating, updating, animating, or verifying 2D pixel art for a game or retro UI. Every command outputs machine-readable JSON on stdout and non-zero exit codes on lint failure so you can iterate autonomously without guessing.

## Core Principles (Do Not Violate)

1. **Draft-Guided Generation Only:** Never prompt diffusion blindly from text for characters, enemies, or bosses. Always start from a 1x side-profile pose draft (`mode8 draft`) so scale, silhouette, and facing direction are locked before generation.
2. **Non-Black Interior Palettes + 1px Outer Outline:** Keep pure black (`#000000`) OUT of interior character/enemy `.gpl` palettes. Use dark chromatic shadows (e.g., `#440c18` oxblood, `#343c5c` iron-blue), pass `--outline-black` to add a crisp 1px `#000000` outer outline, and render over a midnight sky (`#080818`) so sprites never melt into dark backgrounds.
3. **Never Diffuse Animation Frames Individually:** Per-frame diffusion causes head/hood/palette "boiling". Generate ONE approved master sprite (`mode8 gen`), then run `mode8 anim` to generate pixel-locked, zero-boiling frames (`idle`, `walk_0..3`, `jump`, `attack`, `flap`, `charge`).
4. **Pre-Quantization Alpha Keying:** Always key solid magenta (`#ff00ff`) or corner backgrounds *before* palette snapping (`mode8 pixelize` and `mode8 gen` enforce this automatically).
5. **Visual + Quantitative Verification:** Lint every sprite (`mode8 lint`) AND inspect zoomed contact sheets (`--sheet`) before shipping.

## The 5-Step Workflow

### Step 1 - Generate or Pick an Archetype Pose Draft
```bash
mode8 draft humanoid_right --palette artkit/palettes/nes_crimson_hero.gpl --out drafts/hero.png
mode8 draft quadruped_left --palette artkit/palettes/nes_ember_beast.gpl --out drafts/hound.png
mode8 draft boss_quadruped_left --palette artkit/palettes/nes_gilded_boss.gpl --out drafts/boss.png
```
Available archetypes: `humanoid_right`, `humanoid_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `shrine`.

### Step 2 - Generate Draft-Guided Master Sprite via Local ComfyUI
Set `COMFY_URL` if ComfyUI is not on `http://127.0.0.1:8188`.
```bash
mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --preset kleinedit \
  --draft drafts/hero.png \
  --palette artkit/palettes/nes_crimson_hero.gpl \
  --size 32x36 \
  --n 3 \
  --outline-black \
  --midnight-sky \
  --sheet shots/hero_sheet.png \
  --out assets/hero.png
```
- **Recommended preset:** `kleinedit` (FLUX.2 Klein 4B edit model — strongest anatomy, silhouette fidelity, and style consistency).
- **Apache-2.0 fallback:** `zctrl` (Z-Image-Turbo + Canny ControlNet).
- **Style transfer:** `style` (locks style to an approved `--ref` master sprite).
- Inspect `shots/hero_sheet.png` visually and check the JSON fields `iou`, `facing_ok`, and `lint_pass`.

### Step 3 - Generate Zero-Boiling Pixel-Locked Animations
Once the master sprite passes review:
```bash
mode8 anim assets/hero.png \
  --rig humanoid \
  --facing right \
  --out-dir assets \
  --prefix hero \
  --sheet shots/hero_anim_sheet.png
```
Available rigs: `humanoid`, `quadruped`, `boss_quadruped`, `flyer`.
All frames inherit the exact master palette, silhouette proportions, and binary alpha with zero head or color boiling.

### Step 4 - Generate Deterministic Tiles, Weapons, Props & HUD Icons
Avoid noisy diffusion on small tiles, stairs, weapons, and HUD portraits — use `mode8 tile`:
```bash
mode8 tile brick --palette artkit/palettes/nes_cobalt_brick.gpl --out assets/brick.png
mode8 tile stair_up --palette artkit/palettes/nes_cobalt_brick.gpl --out assets/stair_up.png
mode8 tile whip --palette artkit/palettes/nes_flame_prop.gpl --out assets/whip.png
mode8 tile hud_portrait --src assets/hero.png --out assets/hud_hero.png
```
Available kinds: `brick`, `platform`, `stair_up`, `stair_down`, `sconce`, `gate`, `signpost`, `whip`, `whip_power`, `knife`, `flask`, `shard`, `heart`, `hud_portrait`.

### Step 5 - Lint & Live-Engine Render Check
```bash
mode8 lint assets/hero.png --size 32x36 --draft drafts/hero.png --palette artkit/palettes/nes_crimson_hero.gpl
```
JSON contract:
- `pass`: `true` if binary alpha (`0`/`255` only), exact size, palette membership, no stray 1-2px islands, and (when `--draft` is passed) `metrics.draft_iou >= min_iou` with no mirrored-facing error.
- Exit code `0` on pass, `1` on lint fail.

For Godot 4 projects, copy `templates/godot4/nes_hud.gd`, `templates/godot4/art_overlay_template.gd`, and `templates/godot4/verify_render.py` to verify both sprite linting and live sprite-to-actor tracking (`dx < 2.5px`) under `xvfb-run`.
