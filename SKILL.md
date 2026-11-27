---
name: mode8
description: Offline, agent-first pixel-art and zero-boiling sprite animation pipeline using draft-guided local diffusion (ComfyUI + FLUX.2 Klein 4B / Z-Image-Turbo), pixel-locked part articulation, deterministic palette-locked tiles/props/HUD icons, engine-ready export (atlas, Godot SpriteFrames, GIF), and quantitative sprite linting.
---

# Mode 8 - Agent Pixel-Art Pipeline

Use `mode8` whenever creating, updating, animating, exporting, or verifying 2D pixel art for a game or retro UI. Every command outputs machine-readable JSON on stdout with stable exit codes (`0` pass, `1` lint/check failure, `2` CLI usage error, `3` runtime/backend error).

## Core Principles (Do Not Violate)

1. **Draft-Guided Generation Only:** Never prompt diffusion blindly from text for characters, enemies, or bosses. Always start from a 1× side-profile pose draft (`mode8 draft`) so scale, silhouette, and facing direction are locked before generation.
2. **Non-Black Interior Palettes + 1px Outer Outline:** Keep pure black (`#000000`) OUT of interior character/enemy `.gpl` palettes. Pass `--outline-black` to add a crisp 1px `#000000` outer outline, verify with `--check-interior-black`, and render over a midnight sky (`#080818`) so sprites never melt into dark backgrounds.
3. **Never Diffuse Animation Frames Individually:** Per-frame diffusion causes head/palette "boiling". Generate ONE approved master sprite (`mode8 gen`), then run `mode8 anim` to generate pixel-locked, zero-boiling frames (`idle`, `walk_0..3`, `jump`, `windup`, `attack`, `hurt`, `run_0..3`, `charge_0..3`, `bob`, `flare`).
4. **Pre-Quantization Alpha Keying:** Always key solid magenta (`#ff00ff`) or corner backgrounds *before* palette snapping (`mode8 pixelize` and `mode8 gen` enforce this automatically).
5. **Visual + Quantitative Verification:** Lint every sprite (`mode8 lint` / `mode8 verify`) AND inspect zoomed contact sheets (`--sheet`) or preview GIFs (`mode8 export --format gif`) before shipping.

## The 6-Step Workflow

### Step 0 - Check Local ComfyUI Readiness (Before `mode8 gen`)
```bash
mode8 doctor --preset kleinedit
```
If models are missing, run `mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit --dry-run` (then without `--dry-run`).

### Step 1 - Generate or Pick an Archetype Pose Draft
```bash
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
mode8 draft slime --palette nes_ember_beast --out drafts/slime.png
mode8 draft quadruped_left --palette nes_ember_beast --out drafts/hound.png
```
Available archetypes: `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `slime`, `shrine`.
Bundled palettes can be passed by short name (`nes_crimson_hero`, `nes_cobalt_brick`, `nes_ember_beast`, `nes_bone_knight`, `nes_flame_prop`, `nes_gilded_boss`, `nes_master_gothic`, `nes_midnight_bg`) or full path.

### Step 2 - Generate Draft-Guided Master Sprite via Local ComfyUI
Set `COMFY_URL` if ComfyUI is not on `http://127.0.0.1:8188`.
```bash
mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --preset kleinedit \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --size 32x36 \
  --n 3 \
  --outline-black \
  --keep-candidates shots/hero_cands \
  --sheet shots/hero_sheet.png \
  --out assets/hero.png
```
- **`kleinedit` (recommended):** FLUX.2 Klein 4B edit model — strongest anatomy, silhouette fidelity, and optional `--ref` style locking.
- **`zctrl`:** Z-Image-Turbo + Canny ControlNet (`--strength`).
- **`style`:** Z-Image-Turbo + Pixel Art LoRA for backdrops/environments (`--res`, `--midnight-sky`).
- Inspect `shots/hero_sheet.png` visually and check the JSON fields `seed`, `draft_iou`, `draft_iou_mirrored`, `lint_pass`, and `candidates`.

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
Available built-in rigs: `humanoid`, `quadruped`, `boss_quadruped`, `flyer` — or pass `--rig-file custom_rig.json` for custom part-band rigs and `--frames idle,walk` to filter.
Canonical frame names:
- `humanoid`: `idle`, `walk_0..3`, `jump`, `windup`, `attack`, `hurt`
- `quadruped`: `idle`, `run_0..3`
- `boss_quadruped`: `idle`, `breath`, `charge_0..3`, `cast`
- `flyer`: `idle`, `bob`, `flare`

### Step 4 - Generate Deterministic Palette-Locked Tiles, Props & HUD Icons
Avoid noisy diffusion on small tiles, stairs, weapons, and HUD portraits — use `mode8 tile`:
```bash
mode8 tile brick --palette nes_cobalt_brick --out assets/brick.png
mode8 tile stair_up --palette nes_cobalt_brick --out assets/stair_up.png
mode8 tile sword --palette nes_flame_prop --out assets/sword.png
mode8 tile hud_portrait --src assets/hero.png --out assets/hud_hero.png
```
Available kinds: `brick`, `platform`, `stair_up`, `stair_down`, `sconce`, `torch`, `gate`, `signpost`, `crate`, `chest`, `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `hud_portrait`. Every kind respects `--palette`.

### Step 5 - Export Engine-Ready Atlas, Godot `SpriteFrames.tres` & Preview GIF
```bash
mode8 export assets --out-dir exports --name hero --format atlas,godot,gif
```
Outputs `<name>_atlas.png`, `<name>_atlas.json` (TexturePacker/Aseprite format), `<name>.tres` (Godot 4 `SpriteFrames`), and `<name>.gif`.

### Step 6 - Lint, Auto-Fix & Live-Engine Render Verify
```bash
mode8 lint assets/hero.png --size 32x36 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --fix
mode8 verify --assets-dir assets --palette nes_master_gothic
```
- `lint` returns structured `pixels: [[x, y], ...]` on alpha, palette, stray, and interior-black errors.
- For Godot 4 projects, copy MIT-licensed `templates/godot4/nes_hud.gd` and `templates/godot4/art_overlay_template.gd`, and run `mode8 verify --assets-dir assets --project-dir . --probe-scene res://tests/probe.tscn` to verify sprite-to-actor tracking (`dx < 2.5px`) under `xvfb-run`.
