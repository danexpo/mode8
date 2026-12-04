# Mode 8

> **Pixel art that ships.** Offline pixel-art studio, CLI, and MCP server for 2D games.
>
> **[mode8.dev](https://mode8.dev)** · **[Read the FKN Manual](https://mode8.dev/manual/)**

Mode 8 turns shaded pose blockouts and local open-weight diffusion renders into grid-snapped, palette-locked pixel art, articulates one master sprite into flicker-free animation frames, and exports ready-to-run assets for Godot 4, PixiJS, Phaser 3, LÖVE, CSS, Aseprite, and Unity. Everything runs locally on CPU or your own ComfyUI server (FLUX.2 Klein 4B / Z-Image-Turbo) so human artists in Mode 8 Studio and coding agents over CLI or MCP edit the exact same project on disk.

![Mode 8 animated hero loop rendered in Godot 4](site/assets/showcase/hero_loop.webp)

### From Pose Blockout to Palette-Locked Sprite

Start characters from a shaded archetype blockout (`mode8 draft`) so facing, proportions, and silhouette stay locked before a two-pass local diffusion repaint (`mode8 gen`), then animate the approved master without frame-to-frame shimmer (`mode8 anim`).

| Archetype | Shaded Blockout (`mode8 draft`) | Palette-Locked Sprite (`mode8 gen`) |
| :--- | :---: | :---: |
| Side-view knight (`64×72`) | ![Knight blockout](site/assets/showcase/b_knight.png) | ![Knight sprite](site/assets/showcase/m_knight.png) |
| Quadruped wolf (`80×56`) | ![Wolf blockout](site/assets/showcase/b_wolf.png) | ![Wolf sprite](site/assets/showcase/m_wolf.png) |
| Blob slime (`48×40`) | ![Slime blockout](site/assets/showcase/b_slime.png) | ![Slime sprite](site/assets/showcase/m_slime.png) |

---

## Install & 30-Second Offline Quickstart

Core dependencies are only Pillow and NumPy (Python 3.11+). No GPU or ComfyUI is needed for starters, procedural tiles/autotiles, UI kits, fonts, animation, recoloring, FX, linting, or engine exports.

```bash
# Recommended: puts `mode8` globally on PATH (Linux, macOS, Windows — no venv juggling)
uv tool install "mode8[all] @ git+https://github.com/danexpo/mode8.git"

# Connect Claude Code / Codex / Cursor without cloning (installs bundled SKILL.md + prints MCP setup):
mode8 skill --install claude
mode8 skill --mcp-config all

# Or with pip (swap [all] for [studio], [mcp], or drop it for core CLI only):
pip install "mode8[all] @ git+https://github.com/danexpo/mode8.git"
```

Prefer a local clone (also gives you `SKILL.md` on disk)?

```bash
git clone https://github.com/danexpo/mode8.git && cd mode8
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[all]"
```

Build a runnable Godot 4 starter project, export its hero, and run lint + animation stability checks on CPU in seconds:

```bash
mode8 init my-game --template platformer
mode8 export my-game/assets/hero/frames --out-dir my-game/exports/hero --name hero
mode8 lint my-game/assets/hero/master.png --palette nes_master_gothic --quality
mode8 verify --assets-dir my-game/assets/hero/frames --palette nes_master_gothic --check-anim --include-root
mode8 studio my-game
```

`verify --check-anim` scales drift limits to frame height and records skipped vertical/width checks on airborne or pose frames under `skipped_checks`.

---

## User Manual

| Goal | Guide |
| :--- | :--- |
| Build your first starter and open it in Godot 4 | [Quickstart](docs/manual/start/quickstart.md) |
| Generate grid-snapped sprites, portraits, scenes, and icon sets | [Sprites & Generation](docs/manual/make/sprites.md) |
| Rig and animate masters without frame flicker | [Animation](docs/manual/make/animation.md) |
| Build seamless tiles, props, transitions, and autotiles | [Terrain & Autotiles](docs/manual/make/terrain.md) |
| Export atlases, Godot 4 scenes, lighting maps, and multi-engine packs | [Exporting](docs/manual/ship/exporting.md) |
| Co-edit projects from coding agents over MCP and `SKILL.md` | [Agents & MCP](docs/manual/agents/mcp.md) |

---

## Studio, CLI & MCP

- **CLI (30 subcommands):** human-readable summaries on a terminal and one JSON envelope (`{"ok": true|false, ...}`) when piped (`--json` / `--human`, `-q`). Includes 17 bundled palettes, 20 draft archetypes, 60 procedural tile/prop kinds, 8 animation rigs, 14 VFX kinds, deterministic `compose` (`vn` / `iso`) scene builders, bundled `mode8 skill` installer, and 4 runnable Godot 4 starter templates (`mode8 list`).
- **Studio (`mode8 studio DIR`, 60 HTTP routes):** localhost-only pixel editor and AI workbench with 1-click starter onboarding, drag-and-drop PNG/`.aseprite` import, layers, timeline playback, gameplay-box editing, 3×3 tiled painting, ramp-aware shading, live palette editor, candidate compare, and one-click exports.
- **MCP (`mode8 mcp`, 33 tools) + bundled [`SKILL.md`](SKILL.md):** full pipeline, starter scaffolding, scene composition, and conflict-safe project/layer co-editing (`expected_sha256`, shared undo/redo journal, inline PNG previews).

---

## Stability & Versioning

Mode 8 follows [Semantic Versioning](https://semver.org/). The error envelope, exit codes (`0` ok, `1` check failed, `2` input/usage error, `3` runtime/backend error), and one-name-per-concept vocabulary are frozen across CLI, MCP, Studio HTTP, and the Python API (`mode8.__all__`).

- Machine-readable contract: `mode8 schema`
- Human-readable contract: [`docs/CONTRACT.md`](docs/CONTRACT.md)
- Release history & breaking changes: [`CHANGELOG.md`](CHANGELOG.md)

---

## License

- **Toolkit (`mode8/` except the MIT folders below, `SKILL.md`):** licensed under **AGPL-3.0-only** ([`LICENSE`](LICENSE)).
- **Templates, palettes & starter art:** `mode8/templates/` (`godot4/`, `love2d/`), `mode8/palettes/`, and `mode8/starter_art/` are **MIT** (each with its own `LICENSE`) so you can ship them in any commercial or proprietary game without copyleft obligations.
- **Generated art:** Mode 8 claims no copyright or license restrictions over artwork you generate with it.

---

<details>
<summary>Complete CLI command tour (offline + local ComfyUI)</summary>

```bash
# Projects, vocabularies & local ComfyUI checks
mode8 init art-project
mode8 init --list-templates
mode8 list palettes
mode8 list archetypes
mode8 list tiles
mode8 list rigs
mode8 list formats
mode8 doctor --preset kleinedit
mode8 setup --comfy-dir ./comfy --preset kleinedit --dry-run

# Draft -> local AI gen / inpaint / cast -> flicker-free animation (default skeleton rig; --parts optional for custom masks)
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
mode8 gen "knight in a crimson cloak" --draft drafts/hero.png --palette nes_crimson_hero --out assets/hero.png
mode8 inpaint assets/hero.png "horned helmet" --mask drafts/hero.png --palette nes_crimson_hero --out assets/hero.png
mode8 cast cast.json --out-dir exports/cast --dry-run
mode8 anim assets/hero.png --rig humanoid --out-dir assets/hero --prefix hero
mode8 parts assets/hero.png --rig humanoid --out parts/hero_parts.png

# Pixelize, recolor (+ Godot palette-swap shader), VFX, tiles, autotiles, UI & font
mode8 pixelize assets/hero.png --palette nes_crimson_hero --out assets/hero_px.png
mode8 recolor assets/hero --out-dir exports/hero_bone --target-palette nes_bone_knight
mode8 recolor assets/hero --out-dir exports/hero_swap --name hero --shader --variants bone=nes_bone_knight,ember=nes_ember_beast
mode8 fx --kinds hitflash,dissolve --source assets/hero.png --palette nes_crimson_hero --out-dir assets/hero_fx
mode8 fx --kinds explosion,sparkle --palette nes_flame_prop --size 32x32 --out-dir assets/fx
mode8 tile sword --palette nes_master_gothic --out assets/sword.png
mode8 tile grass --palette snes_16bit_overworld --size 32x32 --variants 3 --out assets/grass.png
mode8 autotile grass --palette snes_16bit_overworld --layout blob47 --out-dir exports/terrain
mode8 ui --kinds all --palette nes_master_gothic --style bevel --out-dir exports/ui
mode8 font --out-dir exports/font --name pixel --color '#f8f8f8' --outline '#000000'

# Multi-engine export, 2D lighting maps, Aseprite, import & layer stacks
mode8 export assets/hero --out-dir exports/hero --name hero --formats atlas,godot,gif,godot_scene,normal,emission --parts parts/hero_parts.png --master assets/hero.png
mode8 export assets/hero --out-dir exports/web --name hero \
  --formats pixi,phaser,love2d,css,indexed --palette nes_crimson_hero
mode8 maps assets/hero.png --out-dir exports/hero_maps --parts parts/hero_parts.png
mode8 aseprite export assets/hero --out exports/hero.aseprite --palette nes_crimson_hero
mode8 aseprite import art/wolf.aseprite --out-dir exports/wolf_frames
mode8 import sheets/slime_strip.png --project-root art-project --name slime --cell-size 16x16
mode8 import art/wolf.aseprite --project-root art-project --name wolf --layers keep
mode8 layers list --project-root art-project --asset wolf
mode8 layers add --project-root art-project --asset wolf --image-path art/scar.png --name Scar

# Lint, contract schema & MCP server
mode8 lint assets/hero.png --palette nes_crimson_hero --art-type sprite --draft drafts/hero.png
mode8 schema --section exit_codes
mode8 mcp
```

</details>
