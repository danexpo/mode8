# Mode 8

> **The SNES PPU had Modes 0–7. Mode 8 is the offline, agent-first pixel-art studio & zero-boiling sprite animation pipeline.**

Mode 8 is a lightweight, AGPLv3-licensed Python CLI, MCP server, and interactive pixel-editor studio for creating crisp, authentic 8-bit/16-bit pixel art, deterministic pixel-locked animations, autotiles, Aseprite files, engine-ready atlases, and HUD elements using **100% local open-weight models** (ComfyUI + Apache-2.0 FLUX.2 Klein 4B or Z-Image-Turbo) — designed so **coding agents and human artists can edit the exact same sprites together** on disk.

![Mode 8 Live Godot 4 Demo: NES HUD, Armored Knight, Wolf, Slime, Stairs & Castle Backdrop](docs/images/showcase_demo.png)

---

## Visual Progression

### 1. Archetype Draft → Draft-Guided Master Sprite (`mode8 draft` → `mode8 gen --preset kleinedit`)
![Draft to Sprite Progression](docs/images/draft_to_sprite.png)

### 2. Zero-Boiling Pixel-Locked Animations (`mode8 anim` & `mode8 export`)
![Zero-Boiling Pixel-Locked Sprite Animations](docs/images/animations.png)

| Live Godot 4 Combat Frame (`mode8 verify` `max_dx=0.00`) | Exported Animated Preview (`mode8 export --format gif`) |
| :---: | :---: |
| ![Combat Demo Showcase](docs/images/showcase_combat.png) | ![Knight Animation GIF](docs/images/knight_walk.gif) |

---

## Why Mode 8?

Standard AI image generators break down in real 2D game production for four predictable reasons:

| Failure Mode | Why It Happens | How Mode 8 Solves It |
| :--- | :--- | :--- |
| **Wrong facing / chaotic scale** | Text-only prompts ignore side-profile alignment and hitboxes. | **Draft-Guided Generation (`mode8 draft` → `mode8 gen`):** Start from a 1× archetype pose draft and verify silhouette IoU + mirrored-facing checks via `mode8 lint --draft`. |
| **Animation "boiling"** | Diffusing each walk/attack frame independently mutates faces, hoods, and colors every frame. | **Pixel-Locked Part Articulation (`mode8 anim` / `mode8 parts`):** Diffuse *one* approved master sprite, then articulate proportional bands or painted part-label maps (`parts.png` + `rig.json`) with sparse non-destructive per-frame hand-edit overrides. |
| **Magenta halos & muddy blacks** | Quantizing palettes before keying alpha snaps backgrounds into sprites; `#000000` interiors melt into dark skies. | **Pre-Quantization Keying + Non-Black Interiors:** Alpha keying runs *before* redmean/OKLab palette snapping (with optional Bayer/checker dithering), interior palettes ban `#000000`, and `--outline-black` adds a crisp 1px outer outline over `#080818` midnight sky. |
| **Noisy tiny tiles & UI** | Diffusion struggles on 8px–16px bricks, stairs, weapons, and portraits. | **Deterministic Tile/Autotile/Export Kit (`mode8 tile`, `autotile`, `export`, `aseprite`):** Palette-locked tiles, 16/47-tile blob autotiles, packed atlases, Godot 4 `SpriteFrames.tres` / `TileSet.tres`, Tiled `.tsx`, `.aseprite`, GIFs, and a drop-in 8-bit NES HUD. |

---

## Quickstart

### Install
```bash
git clone https://github.com/danexpo/mode8.git
cd mode8
python3 -m venv .venv
source .venv/bin/activate

# Core CLI only (Pillow + NumPy — installs in seconds)
pip install -e .

# With interactive local GUI (`mode8 studio`) and coding-agent MCP server (`mode8 mcp`)
pip install -e ".[all]"
```

### Launch the Interactive Pixel-Editor & AI Workbench (`mode8 studio`)
```bash
mode8 studio ./my-game-art
```

![Mode 8 Studio Pixel-Editor & AI Workbench](docs/images/studio_gui.png)

Starts a localhost-only (`127.0.0.1`) pixel studio with:
- Integer-zoom nearest-neighbor Canvas2D editor with indexed palette locking (`B` pencil, `E` eraser, `L` line, `R` rect, `G` fill, `I` eyedropper, `M` mask repaint brush, `P` provenance pin brush, `D` Bayer dither, `X` mirror-X)
- `Master`, `Draft`, `Parts` (painted rig label map), `Pins` (hand-painted pixels preserved across AI regen), and non-destructive `Frame` override layers
- Live lint squiggles + IoU meter + 1× in-context midnight-sky preview + onion-skin timeline
- Local ComfyUI generation & masked region "Repaint This" candidate tray (works 100% offline as a pixel editor even with no GPU/ComfyUI)
- Live file-watch sync (`watchfiles` + WebSockets) with content-addressed undo/redo so humans and AI coding agents co-edit the same project safely

### Connect Coding Agents via MCP (`mode8 mcp`)
```bash
mode8 mcp
```
Runs a stdio MCP server exposing Mode 8 tools directly over the in-memory Python engine — returning structured JSON **plus inline PNG `ImageContent` previews** so vision-capable coding agents inspect drafts, contact sheets, animation strips, and atlases natively.

### End-to-End CLI Workflow
```bash
# 0. Initialize a project & check local ComfyUI readiness
mode8 init ./my-game-art
mode8 doctor
# Optional: download Apache-2.0 FLUX.2 Klein 4B weights into your ComfyUI folder
mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit --dry-run

# 1. Create a 1x pose draft (CPU, instant)
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png

# 2. Generate a draft-guided master sprite (Local ComfyUI)
mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --preset kleinedit \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --size 32x36 --n 3 --outline-black \
  --keep-candidates shots/hero_candidates \
  --sheet shots/hero_sheet.png \
  --out assets/hero.png

# 3. Masked region regeneration preserving pinned hand-painted pixels
mode8 inpaint assets/hero.png "gilded horned helmet" \
  --mask masks/helm.png --pins pins/hero_pins.png \
  --palette nes_crimson_hero --out assets/hero.png

# 4. Generate painted part-label maps & zero-boiling animations (CPU, <0.2s)
#    (the part map lives in parts/ and frames in assets/hero/, so assets/ holds only shippable sprites)
mode8 parts assets/hero.png --rig humanoid --out parts/hero_parts.png
mode8 anim assets/hero.png --rig humanoid --parts parts/hero_parts.png \
  --facing right --out-dir assets/hero --prefix hero --sheet shots/hero_anims.png

# 5. Export packed atlas + Godot 4 SpriteFrames.tres + animated GIF + Aseprite
mode8 export assets/hero --out-dir exports --name hero --format atlas,godot,gif
mode8 aseprite export assets/hero --out exports/hero.aseprite --palette nes_crimson_hero

# 6. Deterministic tiles, 16/47-tile blob autotiles, Godot TileSet & Tiled TSX
mode8 tile sword --palette nes_master_gothic --out assets/sword.png
mode8 autotile brick --palette nes_cobalt_brick --layout blob47 --out-dir exports/terrain

# 7. Style-locked multi-character cast batching
mode8 cast cast.json --out-dir exports/cast --dry-run

# 8. Lint, auto-fix & live-engine verification
mode8 lint assets/hero.png --size 32x36 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --fix
mode8 verify --assets-dir assets --palette nes_master_gothic
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero
```

Every subcommand emits machine-readable JSON on stdout with stable exit codes: `0` pass, `1` lint/check failure, `2` CLI usage error, `3` runtime/backend error.

---

## Supported Open-Weight ComfyUI Models

Mode 8 uses overridable JSON ComfyUI API templates (`mode8/workflows/`) with zero custom nodes required:

| Preset | Backend Model | Purpose & Notes | Env Overrides |
| :--- | :--- | :--- | :--- |
| **`kleinedit`** *(recommended)* | FLUX.2 Klein 4B (`flux-2-klein-4b-fp8.safetensors`) + Qwen3-4B CLIP + FLUX.2 VAE | Best draft adherence, anatomy, masked inpainting, and optional `--ref` style locking (Apache-2.0, ~8–13 GB VRAM). | `MODE8_KLEIN_UNET`, `MODE8_KLEIN_CLIP`, `MODE8_KLEIN_VAE` |
| **`zctrl`** | Z-Image-Turbo + Fun-ControlNet-Union (Canny) + Pixel Art LoRA | Fast Apache-2.0 alternative with strict Canny edge locking (`--strength`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_CN`, `MODE8_ZIMAGE_LORA` |
| **`style`** | Z-Image-Turbo + Pixel Art LoRA | Text-to-image pixel-art backdrops and environments (`--res`, `--midnight-sky`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_LORA` |

---

## Drop-In Coding Agent Skill

Mode 8 ships with a ready-to-use [`SKILL.md`](SKILL.md) for **Claude Code**, **T3 Code**, **Pi**, and **Codex**:

```bash
mkdir -p ~/.claude/skills/mode8
cp SKILL.md ~/.claude/skills/mode8/SKILL.md
```

---

## What's Included

```text
mode8/
├── mode8/                  # Core Python package, CLI, MCP server & Studio GUI (AGPL-3.0-only)
│   ├── cli.py              # Unified JSON CLI (17 subcommands)
│   ├── project.py          # File-backed mode8.toml project, provenance sidecars, undo journal & sparse overrides
│   ├── drafts.py           # 11 reusable 1x archetype pose drafts
│   ├── gen.py              # Portable ComfyUI client with JSON templates, batch submit & seed reproducibility
│   ├── inpaint.py          # Masked region regeneration (pinned-pixel safe) & style-locked cast batching
│   ├── doctor.py           # ComfyUI health/model checker (`doctor`) & Apache-2.0 model bootstrapper (`setup`)
│   ├── anim.py             # Zero-boiling pixel-locked rigs + custom JSON `--rig-file` support
│   ├── parts.py            # Indexed `parts.png` label-map animation, draft auto-rigging & pixel pinning
│   ├── tile.py             # Palette-locked deterministic tiles, props, weapons, pickups & HUD portraits
│   ├── autotile.py         # 16/47-tile blob autotiles, seam lint, Godot TileSet.tres & Tiled .tsx
│   ├── export.py           # Packed atlas PNG+JSON, Godot 4 SpriteFrames.tres, and animated preview GIFs
│   ├── aseprite.py         # Pure-Python Aseprite (.ase/.aseprite) binary reader & writer
│   ├── pixelize.py         # Pre-keyed alpha + redmean/OKLab quantization + Bayer/checker dithering
│   ├── lint.py             # Vectorized outline, structured pixel coords, interior-black & IoU/facing checks + --fix
│   ├── verify.py           # Batch asset linter + headless xvfb Godot sprite-tracking (`dx < 2.5px`) gate
│   ├── mcp_server.py       # Stdio MCP server with inline PNG previews & palette/archetype resources
│   ├── studio/             # Local Starlette + WebSocket backend & zero-build Canvas2D pixel workbench UI
│   ├── workflows/          # Overridable ComfyUI API JSON workflow templates
│   └── palettes/           # Bundled non-black-interior .gpl palettes
├── artkit/                 # Curated palettes + pre-generated 1x pose drafts (MIT)
├── templates/godot4/       # Pure GDScript Godot 4 HUD & animated overlay templates (MIT)
├── .github/workflows/      # GitHub Actions CI (Python 3.11–3.13 + wheel packaging check)
├── SKILL.md                # Drop-in skill for Claude Code / T3 Code / Pi / Codex
└── tests/                  # Offline unit, mocked-ComfyUI, MCP, Studio, Aseprite, autotile & CLI test suite
```

---

## License

- **Mode 8 toolkit (`mode8/`, `SKILL.md`):** Licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0-only)** — see [`LICENSE`](LICENSE). Anyone distributing modified versions or offering Mode 8 as a hosted/network service must share their source code under AGPLv3.
- **Generated assets:** Mode 8 claims **no copyright or license restrictions** over sprites, animations, tiles, or other artwork you generate with it (use them freely in commercial or non-commercial games; upstream recommended weights are Apache-2.0).
- **Game engine templates & ArtKit (`templates/`, `artkit/`):** Licensed under the **MIT License** ([`templates/LICENSE`](templates/LICENSE), [`artkit/LICENSE`](artkit/LICENSE)) so you can drop HUD scripts, overlay templates, palettes, and pose drafts straight into any commercial or proprietary game without copyleft obligations.
