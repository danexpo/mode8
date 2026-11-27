# Mode 8

> **The SNES PPU had Modes 0–7. Mode 8 is the offline, agent-first pixel-art & zero-boiling sprite animation pipeline.**

Mode 8 is a lightweight, AGPLv3-licensed Python CLI and agent toolkit for generating crisp, authentic 8-bit/16-bit pixel art, deterministic pixel-locked animations, tiles, props, engine-ready atlases, and HUD elements using **100% local open-weight models** (ComfyUI + Apache-2.0 FLUX.2 Klein 4B or Z-Image-Turbo) — designed from the ground up to be driven autonomously by coding agents (Claude Code, T3 Code, Pi, Codex) or directly from your terminal.

---

## Why Mode 8?

Standard AI image generators break down in real 2D game production for four predictable reasons:

| Failure Mode | Why It Happens | How Mode 8 Solves It |
| :--- | :--- | :--- |
| **Wrong facing / chaotic scale** | Text-only prompts ignore side-profile alignment and hitboxes. | **Draft-Guided Generation (`mode8 draft` -> `mode8 gen`):** Start from a 1× archetype pose draft and verify silhouette IoU + mirrored-facing checks via `mode8 lint --draft`. |
| **Animation "boiling"** | Diffusing each walk/attack frame independently mutates faces, hoods, and colors every frame. | **Pixel-Locked Part Articulation (`mode8 anim`):** Diffuse *one* approved master sprite, then articulate proportional body bands (or custom `--rig-file` JSON rigs) with zero palette drift and 0% head boiling. |
| **Magenta halos & muddy blacks** | Quantizing palettes before keying alpha snaps backgrounds into sprites; `#000000` interiors melt into dark skies. | **Pre-Quantization Keying + Non-Black Interiors:** Alpha keying runs *before* redmean/OKLab palette snapping, interior palettes ban `#000000`, and `--outline-black` adds a crisp 1px outer outline over `#080818` midnight sky. |
| **Noisy tiny tiles & UI** | Diffusion struggles on 8px–16px bricks, stairs, weapons, and portraits. | **Deterministic Tile/Prop/Export Kit (`mode8 tile` + `mode8 export` + `templates/godot4/`):** Palette-locked tiles, props, weapons, portrait crops, packed atlases, Godot 4 `SpriteFrames.tres`, animated preview GIFs, and a drop-in 8-bit NES HUD. |

---

## Quickstart

### Install
```bash
git clone https://github.com/danexpo/mode8.git
cd mode8
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```
Only **Pillow** and **NumPy** are required (`mode8 draft`, `anim`, `tile`, `export`, `lint`, `pixelize`, and `verify` run 100% locally on CPU in milliseconds).

### 0. Check or Bootstrap Local ComfyUI Models (Optional, for `mode8 gen`)
```bash
# Inspect your local or LAN ComfyUI server (defaults to http://127.0.0.1:8188)
mode8 doctor

# Preview or download the recommended Apache-2.0 FLUX.2 Klein 4B weights
mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit --dry-run
mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit
```

### 1. Create a 1× Pose Draft (CPU, instant)
```bash
mode8 draft knight_right \
  --palette nes_crimson_hero \
  --out drafts/hero.png
```
*(Bundled palettes can be referenced by short name like `nes_crimson_hero` or by explicit `.gpl`/`.hex` path.)*

### 2. Generate a Draft-Guided Master Sprite (Local ComfyUI)
Point `COMFY_URL` at any local or LAN ComfyUI server (defaults to `http://127.0.0.1:8188`, works on both AMD ROCm and NVIDIA CUDA):
```bash
export COMFY_URL=http://127.0.0.1:8188

mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --preset kleinedit \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --size 32x36 \
  --n 3 \
  --outline-black \
  --keep-candidates shots/hero_candidates \
  --sheet shots/hero_sheet.png \
  --out assets/hero.png
```

### 3. Generate Zero-Boiling Animation Strips (CPU, <0.2s)
```bash
mode8 anim assets/hero.png \
  --rig humanoid \
  --facing right \
  --out-dir assets \
  --prefix hero \
  --sheet shots/hero_anims.png
```
Canonical frame names: `idle`, `walk_0..3`, `jump`, `windup`, `attack`, `hurt` (humanoid); `idle`, `run_0..3` (quadruped); `idle`, `breath`, `charge_0..3`, `cast` (boss_quadruped); `idle`, `bob`, `flare` (flyer). You can also supply a custom JSON rig with `--rig-file rig.json` or subset frames with `--frames idle,walk`.

### 4. Export Engine-Ready Atlas, Godot `SpriteFrames.tres` & Preview GIF
```bash
mode8 export assets \
  --out-dir exports \
  --name hero \
  --format atlas,godot,gif
```

### 5. Generate Palette-Locked Tiles, Props, Weapons & HUD Portraits (CPU, instant)
```bash
mode8 tile brick --palette nes_cobalt_brick --out assets/brick.png
mode8 tile stair_up --palette nes_cobalt_brick --out assets/stair_up.png
mode8 tile sword --palette nes_flame_prop --out assets/sword.png
mode8 tile hud_portrait --src assets/hero.png --out assets/hud_hero.png
```

### 6. Lint, Auto-Fix & Verify (CI & Agent Gate)
```bash
mode8 lint assets/hero.png \
  --size 32x36 \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --check-interior-black

# Auto-fix binary alpha, stray islands, or off-palette pixels
mode8 lint assets/hero.png --palette nes_crimson_hero --fix

# Verify a whole asset folder (+ optional headless Godot sprite-tracking probe)
mode8 verify --assets-dir assets --palette nes_master_gothic
```
Every subcommand emits machine-readable JSON on stdout and uses stable exit codes: `0` pass, `1` lint/check failure, `2` CLI usage error, `3` runtime/backend error.

---

## Supported Open-Weight ComfyUI Models

Mode 8 uses overridable JSON ComfyUI API templates (`mode8/workflows/`) with zero custom nodes required:

| Preset | Backend Model | Purpose & Notes | Env Overrides |
| :--- | :--- | :--- | :--- |
| **`kleinedit`** *(recommended)* | FLUX.2 Klein 4B (`flux-2-klein-4b-fp8.safetensors`) + Qwen3-4B CLIP + FLUX.2 VAE | Best draft adherence, anatomy, and optional `--ref` style locking (Apache-2.0, ~8–13 GB VRAM). | `MODE8_KLEIN_UNET`, `MODE8_KLEIN_CLIP`, `MODE8_KLEIN_VAE` |
| **`zctrl`** | Z-Image-Turbo + Fun-ControlNet-Union (Canny) + Pixel Art LoRA | Fast Apache-2.0 alternative with strict Canny edge locking (`--strength`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_CN`, `MODE8_ZIMAGE_LORA` |
| **`style`** | Z-Image-Turbo + Pixel Art LoRA | Text-to-image pixel-art backdrops and environments (`--res`, `--midnight-sky`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_LORA` |

---

## Drop-In Coding Agent Skill

Mode 8 ships with a ready-to-use [`SKILL.md`](SKILL.md) for **Claude Code**, **T3 Code**, **Pi**, and **Codex**:

```bash
mkdir -p ~/.claude/skills/mode8
cp SKILL.md ~/.claude/skills/mode8/SKILL.md
```

Every `mode8` subcommand emits compact JSON (including structured `[[x, y], ...]` lint pixel coordinates and reproducible `seed` values) and generates zoomed contact sheets (`--sheet`) and animated GIFs (`mode8 export --format gif`) so your agent can generate, lint, visually inspect, animate, export, and verify sprites in a closed loop.

---

## What's Included

```text
mode8/
├── mode8/                  # Core Python package & `mode8` CLI (AGPL-3.0-only)
│   ├── cli.py              # Unified JSON CLI: draft, gen, anim, tile, export, lint, pixelize, doctor, setup, verify
│   ├── drafts.py           # 11 reusable 1x archetype pose drafts (knight, humanoid, quadruped, boss, flyer, slime, shrine)
│   ├── gen.py              # Portable ComfyUI client with JSON templates, batch submit & seed reproducibility
│   ├── doctor.py           # ComfyUI health/model checker (`doctor`) & Apache-2.0 model bootstrapper (`setup`)
│   ├── anim.py             # Zero-boiling pixel-locked rigs + custom JSON `--rig-file` support
│   ├── tile.py             # Palette-locked deterministic tiles, props, weapons, pickups & HUD portraits
│   ├── export.py           # Packed atlas PNG+JSON, Godot 4 SpriteFrames.tres, and animated preview GIFs
│   ├── pixelize.py         # Pre-keyed alpha + redmean/OKLab quantization + Bayer/checker dithering
│   ├── lint.py             # Vectorized outline, structured pixel coords, interior-black & IoU/facing checks + --fix
│   ├── verify.py           # Batch asset linter + headless xvfb Godot sprite-tracking (`dx < 2.5px`) gate
│   ├── workflows/          # Overridable ComfyUI API JSON workflow templates
│   └── palettes/           # Bundled non-black-interior .gpl palettes (also mirrored in artkit/palettes/)
├── artkit/                 # Curated palettes + pre-generated 1x pose drafts (MIT)
├── templates/godot4/       # Pure GDScript Godot 4 HUD & animated overlay templates (MIT)
├── SKILL.md                # Drop-in skill for Claude Code / T3 Code / Pi / Codex
└── tests/                  # Offline unit, mocked-ComfyUI, export, and CLI test suite
```

---

## License

- **Mode 8 toolkit (`mode8/`, `SKILL.md`):** Licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0-only)** — see [`LICENSE`](LICENSE). Anyone distributing modified versions or offering Mode 8 as a hosted/network service must share their source code under AGPLv3.
- **Generated assets:** Mode 8 claims **no copyright or license restrictions** over sprites, animations, tiles, or other artwork you generate with it (use them freely in commercial or non-commercial games; upstream recommended weights are Apache-2.0).
- **Game engine templates & ArtKit (`templates/`, `artkit/`):** Licensed under the **MIT License** ([`templates/LICENSE`](templates/LICENSE), [`artkit/LICENSE`](artkit/LICENSE)) so you can drop HUD scripts, overlay templates, palettes, and pose drafts straight into any commercial or proprietary game without copyleft obligations.
