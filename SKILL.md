---
name: mode8
description: Offline, agent-first pixel-art studio and boil-free animation pipeline (CLI, 33 MCP tools, local Studio) for sprites, top-down heroes, portraits, isometric assets, scenes, icon sets, procedural tiles/autotiles, 9-slice UI kits, BMFont pixel fonts, palette swaps, VFX, scene composition, Aseprite, and multi-engine exports.
---

# Mode 8 — Agent Core Guide

Use `mode8` (CLI or `mode8 mcp`) whenever creating, editing, animating, exporting, or verifying 2D pixel art for a game or retro UI.

## Reference Files (Load on Demand)

Read only what the current task needs:
- **[`skill/cli.md`](skill/cli.md)** — All 30 CLI subcommands, flags, limits, and vocabularies (`mode8 list` / `mode8 schema`).
- **[`skill/mcp.md`](skill/mcp.md)** — All 33 MCP tools, conflict-safe co-editing (`expected_sha256`), layer stack rules (`on_layers`), and Studio interop.
- **[`skill/recipes.md`](skill/recipes.md)** — Copy-paste end-to-end workflows (character, slime/enemy, terrain/autotiles/transitions, UI kit + font, multi-engine export, Godot lighting maps, palette swaps).

## Core Pipeline

1. **Start or import:** `mode8 init DIR --template platformer|topdown|isometric|scifi` for a runnable Godot 4 starter, `mode8 init DIR` for an empty project, or `mode8 import SRC --project-root DIR --name ASSET` for existing sheets, frame folders, or `.aseprite` files (never redraw imported art).
2. **Draft & generate (GPU / local ComfyUI):** `mode8 draft <archetype>` (or `--source concept.png`) → `mode8 gen "<subject>" --art-type sprite --draft ...` (2 passes by default), `mode8 icons ITEM... --out-dir DIR` for matching icon sets, `mode8 inpaint` for masked edits, `mode8 cast` for style-locked batches.
3. **Procedural art (CPU, deterministic):** `mode8 tile` (60 kinds, `--variants`, `--shadow`), `mode8 autotile` (blob16/47 + two-terrain transitions), `mode8 ui` (9-slice kit + Godot Theme), `mode8 font` (191 Latin-1 glyphs + kerning), `mode8 fx` (14 kinds), `mode8 recolor` (material-aware palette swaps + Godot shader), `mode8 pixelize`.
4. **Animate (boil-free):** `mode8 parts` (optional painted part map) → `mode8 anim` (8 built-in rigs including `blob`; writes `<prefix>.anim.json` with per-frame `durations` ticks and `stride_px` for legged walks).
5. **Check & export:** `mode8 lint` / `mode8 verify` → `mode8 export` (atlas, Godot 4 SpriteFrames/Scene/Lighting, GIF, PixiJS, Phaser 3, LÖVE, CSS, indexed PNG, Unity experimental), `mode8 maps`, `mode8 aseprite`.

## Key Principles (Do Not Violate)

1. **Pick the art type first:** Pass `--art-type sprite|topdown|portrait|isometric|scene|icon` (`64×72`, `48×48`, `96×96`, `96×96`, `240×135`, `32×32`). There is **no `--art-type tile`** — build terrain with `mode8 tile` and `mode8 autotile`.
2. **Draft-guided characters, never diffuse frames:** Start characters/enemies/mechs from `mode8 draft` (describe only the subject in prompts). Generate ONE master with `mode8 gen` (2 passes by default with `--draft`, `--passes 1|2`), then articulate with `mode8 anim`. Use `mode8 icons` for up to 16 matching icons.
3. **Backgrounds & outlines:** `--bg` accepts `transparent` (key to alpha), `fill` (key + darkest neutral; default for portraits), or `keep` (default for scenes); old `corners`/`opaque`/`none` fail. Keep `#000000` out of interior palettes; `gen`, `tile`, `ui`, and `cast` outline in the palette's darkest color by default (`--outline-black` restores `#000000`).
4. **Palettes:** Bundled palettes pass by short name (`mode8 list palettes`); project-local palettes created in Studio/import sit in `palettes/` — pass `--palette palettes/<name>.gpl` on CLI commands outside project-aware tools. Inside a `mode8.toml` project, `--palette` defaults to `default_palette`.
5. **Co-edit & layer stack safety:** On a `mode8.toml` project open in Studio, use `mode8_project_*` MCP tools (or `mode8 layers`), always passing `expected_sha256` and keeping `respect_pins=true`. On layered assets, edit one layer (`mode8_project_save_layer` / `mode8 layers set`); `mode8_project_save_master` refuses layered assets (`LayeredAssetError`) unless `on_layers="flatten"` is explicitly requested.
6. **Verify & advisory quality checks:** `mode8 lint --art-type <type>` runs gating rules (`grid`, `fidelity`, `detail_loss`, `sharpness`, `value_structure`, `bg_shape`, `key_residue`, ...). `lint --quality` (`orphan_pixels`, `jaggies`, `ramp_harmony`) is advisory unless `--quality-strict`. Run `mode8 verify --assets-dir DIR --palette PAL --check-anim --include-root` for loose frame folders; airborne/pose/deforming (`blob`) checks skipped intentionally are listed in `skipped_checks`.

## Contract: Envelope & Exit Codes

- **Output:** Human summary on a TTY, one JSON object on stdout when piped. In a PTY, pass `--json` (or `MODE8_FORMAT=json`); `-q` silences success. Never guess flags or names — query `mode8 schema` and `mode8 list`.
- **Envelope:** Success `{"ok": true, ...}` (checks also set top-level `pass: true|false`); failure `{"ok": false, "error": {"type", "msg", ...}}`. Branch on `ok` and `error.type`, never `msg`. Failures inside a successful report use `failure: {type, msg}` or `null`.
- **Exit codes:**
  - `0` — Success (`ok: true`, checks passed).
  - `1` — Check failed (`ok: true, pass: false`: `lint`, `verify`, `--quality-strict`, `doctor`, `gen`/`ui`/`init`/`setup` gate). Inspect `errors` / `issues` / `failed_assets` / `hints`, fix, and re-run. If `doctor` exits `1` (ComfyUI unreachable), stay on CPU-only commands.
  - `2` — Bad input / nothing written (`UsageError`, `InputError` with `param`/`suggestions`/`hint`, `NotFoundError`, `AssetExistsError`, `NothingToUndoError`/`NothingToRedoError`). Fix the call; never retry unchanged.
  - `3` — Runtime/backend failure (`BackendError` with `hint`/`start_command`/`log_path`, `ConflictError` → re-read & rebase on new `master_sha256`, `LayeredAssetError` → edit a layer, `ProjectVersionError` → ask user to upgrade). Ctrl-C exits `130`.
