---
name: mode8
description: Offline, agent-first pixel-art studio and zero-boiling sprite animation pipeline using draft-guided local diffusion (ComfyUI + FLUX.2 Klein 4B / Z-Image-Turbo), painted part-label articulation, non-destructive overrides, deterministic palette-locked tiles/autotiles, Aseprite & Godot 4 export, MCP server, and quantitative sprite linting.
---

# Mode 8 - Agent Pixel-Art Pipeline

Use `mode8` (CLI or `mode8 mcp`) whenever creating, updating, animating, exporting, or verifying 2D pixel art for a game or retro UI. Every command outputs machine-readable JSON on stdout with stable exit codes (`0` pass, `1` lint/check failure, `2` CLI usage error, `3` runtime/backend error).

## Core Principles (Do Not Violate)

1. **Draft-Guided Generation Only:** Never prompt diffusion blindly from text for characters, enemies, or bosses. Always start from a 1× side-profile pose draft (`mode8 draft`) so scale, silhouette, and facing direction are locked before generation.
2. **Non-Black Interior Palettes + 1px Outer Outline:** Keep pure black (`#000000`) OUT of interior character/enemy `.gpl` palettes. Pass `--outline-black` to add a crisp 1px `#000000` outer outline, verify with `--check-interior-black`, and render over a midnight sky (`#080818`) so sprites never melt into dark backgrounds.
3. **Never Diffuse Animation Frames Individually:** Per-frame diffusion causes head/palette "boiling". Generate ONE approved master sprite (`mode8 gen`), then run `mode8 anim` (with built-in rigs, `--rig-file`, or `--parts parts.png`) to generate pixel-locked, zero-boiling frames (`idle`, `walk_0..3`, `jump`, `windup`, `attack`, `hurt`, `run_0..3`, `charge_0..3`, `bob`, `flare`).
4. **Pre-Quantization Alpha Keying:** Always key solid magenta (`#ff00ff`) or corner backgrounds *before* palette snapping (`mode8 pixelize` and `mode8 gen` enforce this automatically).
5. **Respect Human Edits & Provenance:** In a `mode8.toml` project (`mode8 init`), keep hand-painted pixels intact via `--pins` during `mode8 inpaint` and keep sparse per-frame `overrides/` intact when re-rigging.
6. **Visual + Quantitative Verification:** Lint every sprite (`mode8 lint` / `mode8 verify`) AND inspect zoomed contact sheets (`--sheet`) or preview GIFs (`mode8 export --format gif`) before shipping.

## Key Commands

```bash
# Project & diagnostics
mode8 init ./art-project
mode8 doctor --preset kleinedit
mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit --dry-run

# Draft -> Draft-guided master -> Masked inpaint / Style-locked cast
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
mode8 gen "8-bit NES pixel-art knight wearing crimson cloak, crisp pixel art" \
  --preset kleinedit --draft drafts/hero.png --palette nes_crimson_hero \
  --size 32x36 --n 3 --outline-black --keep-candidates shots/cands \
  --sheet shots/hero_sheet.png --out assets/hero.png
mode8 inpaint assets/hero.png "horned helmet" --mask masks/helm.png --pins pins/hero.png \
  --palette nes_crimson_hero --out assets/hero.png
mode8 cast cast.json --out-dir exports/cast

# Painted parts & zero-boiling animations (part map in parts/, frames in assets/hero/)
mode8 parts assets/hero.png --rig humanoid --out parts/hero_parts.png
mode8 anim assets/hero.png --rig humanoid --parts parts/hero_parts.png \
  --facing right --out-dir assets/hero --prefix hero --sheet shots/hero_anim.png

# Deterministic tiles, autotiles & engine export
mode8 tile sword --palette nes_master_gothic --out assets/sword.png
mode8 autotile brick --palette nes_cobalt_brick --layout blob47 --out-dir exports/terrain
mode8 export assets/hero --out-dir exports --name hero --format atlas,godot,gif
mode8 aseprite export assets/hero --out exports/hero.aseprite --palette nes_crimson_hero

# Lint, auto-fix, verify, MCP & interactive GUI
mode8 lint assets/hero.png --size 32x36 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --fix
mode8 verify --assets-dir assets --palette nes_master_gothic --exclude '*_sheet.png,*_atlas.png'
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero
mode8 mcp
mode8 studio ./art-project
```

*Godot 4 headless probe tip (`mode8 verify --project-dir ... --probe-scene ...`):* set `renderer/rendering_method="gl_compatibility"` in `project.godot` for `xvfb-run` compatibility, and emit `SYNC_CHECK frame=<N> dx=<float>` every N physics ticks plus in `_exit_tree()` (since `--quit-after 180` counts main-loop iterations).

Available archetypes: `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `slime`, `shrine`.
Available tile kinds: `brick`, `platform`, `stair_up`, `stair_down`, `sconce`, `torch`, `gate`, `signpost`, `crate`, `chest`, `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `hud_portrait`.
Bundled palettes (pass by short name or path): `nes_crimson_hero`, `nes_cobalt_brick`, `nes_ember_beast`, `nes_bone_knight`, `nes_flame_prop`, `nes_gilded_boss`, `nes_master_gothic`, `nes_midnight_bg`.
