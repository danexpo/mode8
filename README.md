# Mode 8

> **The SNES PPU had Modes 0–7. Mode 8 is the offline, agent-first pixel-art & zero-boiling sprite animation pipeline.**

Mode 8 is a lightweight, AGPLv3-licensed Python CLI and agent toolkit for generating crisp, authentic 8-bit/16-bit pixel art, deterministic pixel-locked animations, tiles, props, and HUD elements using **100% local open-weight models** (ComfyUI + Apache-2.0 FLUX.2 Klein 4B or Z-Image-Turbo) — designed from the ground up to be driven autonomously by coding agents (Claude Code, T3 Code, Pi, Codex) or directly from your terminal.

---

## Why Mode 8?

Standard AI image generators break down in real 2D game production for four predictable reasons:

| Failure Mode | Why It Happens | How Mode 8 Solves It |
| :--- | :--- | :--- |
| **Wrong facing / chaotic scale** | Text-only prompts ignore side-profile alignment and hitboxes. | **Draft-Guided Generation (`mode8 draft` -> `mode8 gen`):** Start from a 1x archetype pose draft and verify silhouette IoU + mirrored-facing checks via `mode8 lint --draft`. |
| **Animation "boiling"** | Diffusing each walk/attack frame independently mutates faces, hoods, and colors every frame. | **Pixel-Locked Part Articulation (`mode8 anim`):** Diffuse *one* approved master sprite, then articulate proportional body bands with zero palette drift and 0% head boiling. |
| **Magenta halos & muddy blacks** | Quantizing palettes before keying alpha snaps backgrounds into sprites; `#000000` interiors melt into dark skies. | **Pre-Quantization Keying + Non-Black Interiors:** Alpha keying runs *before* redmean palette snapping, interior palettes ban `#000000`, and `--outline-black` adds a crisp 1px outer outline over `#080818` midnight sky. |
| **Noisy tiny tiles & UI** | Diffusion struggles on 8px–16px bricks, stairs, weapons, and portraits. | **Deterministic Tile/Prop/HUD Kit (`mode8 tile` + `templates/godot4/`):** Pixel-exact tiles, carved stairs, sconces, weapons, portrait crops, and a drop-in 8-bit NES HUD. |

---

## Quickstart

### Install
```bash
git clone https://github.com/your-org/mode8.git
cd mode8
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```
Only **Pillow** and **NumPy** are required (`mode8 draft`, `anim`, `tile`, `lint`, and `pixelize` run 100% locally on CPU in milliseconds).

### 1. Create a 1x Pose Draft (CPU, instant)
```bash
mode8 draft humanoid_right \
  --palette artkit/palettes/nes_crimson_hero.gpl \
  --out drafts/hero.png
```

### 2. Generate a Draft-Guided Master Sprite (Local ComfyUI)
Point `COMFY_URL` at any local or LAN ComfyUI server (defaults to `http://127.0.0.1:8188`, works on both AMD ROCm and NVIDIA CUDA):
```bash
export COMFY_URL=http://127.0.0.1:8188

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

### 3. Generate Zero-Boiling Animation Strips (CPU, <0.2s)
```bash
mode8 anim assets/hero.png \
  --rig humanoid \
  --facing right \
  --out-dir assets \
  --prefix hero \
  --sheet shots/hero_anims.png
```

### 4. Generate Tiles, Weapons, Props & HUD Portraits (CPU, instant)
```bash
mode8 tile brick --palette artkit/palettes/nes_cobalt_brick.gpl --out assets/brick.png
mode8 tile stair_up --palette artkit/palettes/nes_cobalt_brick.gpl --out assets/stair_up.png
mode8 tile whip --palette artkit/palettes/nes_flame_prop.gpl --out assets/whip.png
mode8 tile hud_portrait --src assets/hero.png --out assets/hud_hero.png
```

### 5. Lint Sprites (CI & Agent Gate)
```bash
mode8 lint assets/hero.png \
  --size 32x36 \
  --draft drafts/hero.png \
  --palette artkit/palettes/nes_crimson_hero.gpl
```
Returns strict JSON (`{"pass": true, "errors": [], "warnings": [], "metrics": {"colors": 10, "draft_iou": 0.84, "draft_iou_mirrored": 0.56}}`) and exits `0` on pass, `1` on failure.

---

## Supported Open-Weight ComfyUI Models

Mode 8 uses clean, portable ComfyUI API graphs with zero proprietary dependencies:

| Preset | Backend Model | License / Notes | Env Override |
| :--- | :--- | :--- | :--- |
| **`kleinedit`** *(recommended)* | FLUX.2 Klein 4B (`flux-2-klein-4b-fp8.safetensors`) + Qwen3-4B CLIP + FLUX.2 VAE | Best draft adherence, human/creature anatomy, and low-res clarity (~15–20s on 16GB GPU). | `MODE8_KLEIN_UNET`, `MODE8_KLEIN_CLIP`, `MODE8_KLEIN_VAE` |
| **`zctrl`** | Z-Image-Turbo + Canny ControlNet | Fast Apache-2.0 alternative with strict edge locking. | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_CN` |
| **`style`** | FLUX.2 Klein 4B with `--ref` style anchor | Locks a new sprite's shading and proportions to an approved master sprite. | Same as `kleinedit` |

---

## Drop-In Coding Agent Skill

Mode 8 ships with a ready-to-use [`SKILL.md`](SKILL.md) for **Claude Code**, **T3 Code**, **Pi**, and **Codex**:

```bash
mkdir -p ~/.claude/skills/mode8
cp SKILL.md ~/.claude/skills/mode8/SKILL.md
```

Every `mode8` subcommand emits compact JSON and generates zoomed contact sheets (`--sheet`) so your agent can generate, lint, visually inspect, animate, and wire sprites into your game engine in a closed loop.

---

## What's Included

```text
mode8/
├── mode8/                  # Core Python package & `mode8` CLI
│   ├── cli.py              # Unified subcommands: draft, gen, anim, tile, lint, pixelize
│   ├── drafts.py           # 8 reusable 1x side-profile archetype pose drafts
│   ├── gen.py              # Portable ComfyUI client (kleinedit, zctrl, style)
│   ├── anim.py             # Proportional pixel-locked rigs (humanoid, quadruped, boss_quadruped, flyer)
│   ├── tile.py             # Deterministic tiles, stairs, weapons, props & HUD portrait crops
│   ├── pixelize.py         # Pre-quantization alpha keying + median snap + redmean palette map
│   └── lint.py             # Binary alpha, palette, stray-island, IoU & mirrored-facing checks
├── artkit/
│   ├── palettes/           # 8 curated non-black-interior NES gothic .gpl palettes
│   └── drafts/             # Pre-generated 1x pose drafts + contact sheet
├── templates/godot4/
│   ├── nes_hud.gd          # Drop-in 8-bit NES HUD (3x5 bitmap font, ticks, portrait, boss plaque)
│   ├── art_overlay_template.gd  # Velocity-gated 4-frame overlay + F1/F2 live toggle + #080818 sky
│   └── verify_render.py    # Headless xvfb + Godot sprite-tracking (dx < 2.5px) & lint gate
├── SKILL.md                # Drop-in skill for Claude Code / T3 Code / Pi / Codex
└── tests/                  # Full offline unit + CLI test suite
```

---

## License

- **Mode 8 toolkit (`mode8/`, `SKILL.md`):** Licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0-only)** — see [`LICENSE`](LICENSE). Anyone distributing modified versions or offering Mode 8 as a hosted/network service must share their source code under AGPLv3.
- **Generated assets:** Mode 8 claims **no copyright or license restrictions** over sprites, animations, tiles, or other artwork you generate with it (use them freely in commercial or non-commercial games; upstream recommended weights are Apache-2.0).
- **Game engine templates & ArtKit (`templates/`, `artkit/`):** Licensed under the **MIT License** ([`templates/LICENSE`](templates/LICENSE), [`artkit/LICENSE`](artkit/LICENSE)) so you can drop HUD scripts, overlay templates, palettes, and pose drafts straight into any commercial or proprietary game without copyleft obligations.
