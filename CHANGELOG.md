# Changelog

All notable changes to Mode 8 are documented in this file.

Entries are grouped by release, newest first, under **Added**, **Changed**, **Fixed**, and **Security** headings. Versions follow semantic versioning.

## [0.9.0] - 2026-11-28

"Ship Anywhere": the same packed atlas now loads in PixiJS, Phaser 3, LÖVE, plain CSS, palette-indexed pipelines, and (experimentally) Unity, next to new UI-kit, bitmap-font, and starter-project generators.

### Added

- **Pluggable engine export seam** (`mode8/engines/`): `export_sprites` packs the atlas once and hands every engine writer the same immutable `ExportContext` (frames, atlas, metadata, animations, feet pivot, palette, options). `ENGINE_FORMATS`, `EXPERIMENTAL_ENGINE_FORMATS`, `format_stability()`, and a per-engine `validate` hook that runs before any file is written. `export_sprites` gained `palette=` and `engine_options=` (`pixels_per_unit`, `guid_namespace`).
- **Six engine formats** for `mode8 export --format` / `mode8_export` (each also writes `<name>_atlas.png` + `<name>_atlas.json`, and each report carries a `stability` tag):
  - `pixi`: `<name>_pixi.json`, a PixiJS v8 Spritesheet whose frames carry a normalized `anchor` (the feet pivot) and whose per-animation fps / loop live under `meta.mode8`.
  - `phaser`: `<name>_phaser_anims.json`, Phaser 3 Animation Manager JSON (keys `<name>_<animation>`, `frameRate`, `repeat`), loadable with `this.load.animation`.
  - `love2d`: `<name>.lua`, a self-contained Lua table of frames, pivot, and animations.
  - `css`: `<name>.css` (script-free sprite classes and `steps()` keyframes) + `<name>_demo.html`.
  - `indexed`: `<name>_indexed.png` (mode `P`, index 0 transparent, `--palette` order) + `<name>.hex`.
  - `unity` (**experimental**): `<name>_atlas.png.meta`, a `TextureImporter` that slices the atlas into Sprite Multiple with point filtering, Y-flipped rects, custom pivots, and stable hash-derived GUIDs.
- **Engine export flags**: `mode8 export --palette`, `--pixels-per-unit`, and `--unity-guid-namespace`; `palette`, `pixels_per_unit`, and `guid_namespace` on `mode8_export`.
- **Engine conformance suite** (`tests/conformance/`): PixiJS 8.23.0 and Phaser 3.90.0, pinned in a committed `package-lock.json`, load a multi-animation export (and the BMFont export) in headless Chromium and check frame rects, `defaultAnchor`, animation frames, `frameRate`, and `repeat`. Opt-in with `MODE8_CONFORMANCE=1`, and run by a new `conformance` CI job.
- **`mode8 ui`** and `mode8_ui` (`mode8/ui.py`): palette-locked, deterministic 9-slice UI kits — `dialog_box`, `panel`, `button` (normal / hover / pressed / disabled), `slot_frame`, `health_bar` (frame / fill) — in `bevel`, `flat`, `rounded`, and `scifi` styles, with a JSON manifest (margins, content insets, minimum size), one Godot `StyleBoxTexture` per piece, and a Godot `Theme`. `--from PNG --margins L,T,R,B` re-exports a hand-edited piece.
- **`mode8 font`** and `mode8_font`: the built-in 5×7 pixel font as an AngelCode BMFont text `.fnt` + PNG atlas + JSON metrics, with outline, drop shadow, and integer scale, byte-deterministic.
- **Starter projects** (`mode8/starters.py`): `mode8 init DIR --template platformer|topdown|isometric|scifi` (`--force` to regenerate, `--list-templates` to list) and `mode8_project_init` scaffold a project of journaled, lint-clean CPU-generated assets — a hero with animation frames, tiles, props, one asset per UI kind, the UI kit in `exports/ui/`, and the font in `exports/font/`.
- **Studio**: the Export pane groups formats into Godot, Web (PixiJS, Phaser, CSS), and Other (LÖVE, Indexed PNG, Unity — tagged experimental) with an indexed-palette picker and a pixels-per-unit field; the New Asset dialog has a **UI Kit** option (kind + style, `POST /api/assets` with `{ui_kind, style}`); `/api/info` lists `engine_formats` (with stability), `ui_kinds`, and `ui_styles`.
- The CLI now has 25 subcommands (`ui`, `font`) and the MCP server 28 tools (`mode8_ui`, `mode8_font`, `mode8_project_init`).

### Changed

- The pivot shared by every engine format is derived from the master (`--master`), else the `idle` frame, else the first frame — the same feet pivot the Godot scene uses — so every engine plants the feet on the same pixel.
- Engines that need a normalized anchor (`pixi`, `unity`) clamp the shared pivot into each frame (frames are top-left aligned); their reports list the affected frames under `pivot_clamped`.
- The export `name` is validated for every format (non-empty, at most 128 characters, no path separators, control characters, `<>:"|?*`, `..`, or leading `.`) before anything is written.
- `mode8 ui --from` rejects `--size` and `--style` (a re-export keeps the hand-edited PNG's size and look) instead of ignoring them; `mode8_ui` likewise requires `size` / `style` to be omitted with `source`.
- UI-kit assets record their provenance under `ui: {kind, style, state, margins, content, min_size}` in the asset sidecar (Studio and starter projects alike).
- The Studio export route serves `.fnt` files and every text export (`.lua`, `.css`, `.html`, `.meta`, `.hex`) as `text/plain` attachments with `X-Content-Type-Options: nosniff`, so an exported demo page can never execute in the Studio origin.

### Fixed

- The headless-Chromium test harness always disables the D-Bus session bus for the browser it launches, instead of inheriting a desktop session's bus, so browser tests behave the same inside and outside a graphical session.

## [0.8.0] - 2026-11-28

### Added

- **Multi-layer sprite stacks** (`mode8/project.py`): assets can carry a transactional layer stack (`layers/layers.json`, up to 32 layers) with per-layer visibility and opacity. `master.png` is always exactly `flatten_layers(stack)`, and every layer operation is a single undoable journal entry.
- **`mode8 layers`** subcommand: `list`, `add`, `set`, `remove`, `order`, `merge`, and `flatten`, with `--expected-sha256` / `--expected-layer-sha256` conflict guards and an `--actor` journal label. The CLI now has 23 subcommands.
- **Real multi-layer Aseprite files**: `write_aseprite_layers` writes one Aseprite layer per stack entry (visibility, opacity, and blend mode preserved), and the reader returns the layers. `mode8 aseprite export --project DIR --asset NAME --layers --out FILE` exports a project asset's stack.
- **Layer-preserving import**: `mode8 import --layers keep|flatten` (default `flatten`) keeps an Aseprite master frame's layers as the asset's layer stack.
- **Three new MCP tools (25 total)**: `mode8_project_layers` (read the stack with per-layer SHA-256, a flattened preview, and a per-layer contact sheet), `mode8_project_save_layer` (add a layer or replace one layer's pixels, pin-safe), and `mode8_project_edit_layers` (`init`, `set`, `reorder`, `delete`, `duplicate`, `merge_down`, `flatten`).
- **Foliage-safe emission presets** (`mode8/maps.py`): `--emissive auto|neon|flame|none`, custom `#rrggbb` colors, and unions such as `neon,#ffcc00`. The preset gate is tunable with `--emissive-min-chroma` (default 0.13), `--emissive-min-lightness` (default 0.58), and `--emissive-exclude`, on both `mode8 export` and `mode8 maps`. Reports include `emissive_coverage` and an `emission_coverage_high` warning above 25% coverage.
- **Advisory pixel-art quality linter** (`mode8/quality.py`): the `orphan_pixels`, `jaggies`, and `ramp_harmony` rules, enabled with `--quality`, `--quality-strict` (warnings exit 1), and `--quality-rules` on `mode8 lint` and `mode8 verify`, and with `quality` / `quality_rules` on `mode8_lint` and `mode8_verify`.
- **Built-in 5×7 pixel font** (`mode8/font.py`): 95 printable ASCII glyphs with binary alpha and no system-font dependency, used for crisp contact-sheet labels.
- **Multi-row contact sheets** (`mode8/sheet.py`): sheets wrap into grouped rows at most 1600 px wide and strip the shared filename stem from labels. `--sheet-cols N` (default 12) on `gen`, `inpaint`, `anim`, and `fx`, and `sheet_cols` on `mode8_anim` and `mode8_fx`.
- **Studio Layers panel**: eye toggle, double-click rename, opacity slider, and add / duplicate / delete / move up / move down / merge down / flatten. Layers composite live, the server flatten stays authoritative, and a confirmation dialog appears before an edit would flatten a layered asset.
- **Atomic Offset ½ in the Studio**: `POST /api/assets/{name}/wrap-shift` shifts the master, every layer, the pins, and the part map in one transaction, so a single `Ctrl+Z` restores them all.
- **Studio quality and emission controls**: a `Quality checks` lint toggle (`#opt-quality`), an emission preset selector with custom tokens in the Export pane (`#ex-emissive`), and `<name>_layers.aseprite` export for layered assets.
- **Test infrastructure**: a headless Chromium CDP harness (`tests/browser_harness.py`) and a Studio end-to-end suite that skips cleanly without a browser (set `CHROMIUM_BIN`), a dependency-free Node test suite for the Studio scripts (`tests/js/*.test.mjs`), and CI jobs for JavaScript (Node 22) and a pinned, checksum-verified Godot 4 headless run.

### Changed

- `save_master(..., on_layers="error"|"flatten")` and the `on_layers` parameter of `mode8_project_save_master`: overwriting the master of a layered asset raises `LayeredAssetError` by default. `on_layers="flatten"` replaces the master and drops the stack in one undoable entry.
- `wrap_shift` is now a project-level transaction covering the master, layers, pins, and parts instead of a client-side pixel shift.

## [0.7.0] - 2026-11-28

### Added

- **`mode8 import`** and `mode8_import`: bring a PNG sprite sheet or strip, a folder of frame PNGs, or an `.ase` / `.aseprite` file into a `mode8.toml` project, with named frames, inferred or tagged animations, and an extracted palette.
- **Playable Godot 4 scenes** (`mode8/boxes.py`, `--format ...,godot_scene`): a stable feet pivot, body hurtbox, per-frame attack hitboxes (refined by `parts.png`), a simplified collision polygon, and a drop-in `CharacterBody2D` `.tscn` whose `AnimationPlayer` toggles the `Hitbox` in sync with the animation.
- **2D lighting maps** (`mode8 maps`, `mode8_maps`, `--format ...,normal,emission`): per-part bevelled, pixel-quantized normal maps, OKLab emission masks, aligned atlases, a Godot `CanvasTexture`, and an additive emission shader and material.
- **Studio Live Palette Editor**: edit, reorder, add, and remove colors, a hue-shifted Ramp Builder, `.gpl` / `.hex` import with drag-and-drop, a pixel-exact Live Swap Preview, and opt-in Godot Scene / Normal Map / Emission Map export checkboxes.

## [0.6.0] - 2026-11-28

### Added

- **Adaptive chroma-key and edge despill**: `--key auto` picks the key color furthest (OKLab) from the palette, and despill removes key-tinted fringe pixels before quantization (`--key`, `--no-despill`, and `key_fringe` lint diagnostics).
- **Palette-swap variants** (`mode8 recolor`): deterministic ramp-preserving recolors, with `--shader` export of a Godot 4 `palette_swap.gdshader`, its lookup texture, and a `ShaderMaterial`.
- **Deterministic VFX frames** (`mode8 fx`): sprite-derived `hitflash`, `dissolve`, `spawn`, `shatter`, `afterimage`, and `outline_pulse`, and standalone `impact`, `slash_arc`, `explosion`, `smoke_puff`, and `sparkle`.
- **Project-aware MCP co-editing**: the `mode8_project_*` tools with `expected_sha256` optimistic concurrency, pin preservation, overrides, and shared undo / redo, plus `mode8_check_animation` and `mode8 verify --check-anim`.
- **Studio artist tools**: Marquee Select & transform (`Q`), a 3×3 Tiled Canvas (`T`) with wrap painting and Offset ½, Pixel-Perfect strokes, a ramp-aware Shade brush (`U`), Color Replace, AI Style Reference / Auto Colors / Background controls, Candidate Compare with a wipe divider, and a four-way backdrop cycle (`K`).

## [0.5.0] - 2026-11-27

### Added

- **Art-type profiles** (`--art-type sprite|portrait|isometric|topdown|scene|icon|tile`) with aspect-matched native rendering, `--colors N` auto-palettes, `--metric oklab|redmean`, `--dither`, `--bg corners|none|opaque`, `--outline` / `--no-outline`, and seamless `--tile-x` / `--tile-y` wrapping.
- **Multi-genre starter kits**: 8 new bundled palettes, 9 new archetype drafts, 3 new rigs (`topdown`, `mech`, `vehicle`), and 9 new procedural tiles and props.
- **Studio**: New Asset starter presets, a per-asset art type, Art Type and Quantize & Tiling controls, and auto-fit for large canvases (up to 480×270).

## [0.4.1] - 2026-11-27

### Added

- Responsive Studio drawers, touch painting, and pinch-to-zoom on tablets and phones.
- `mode8 verify --exclude` and `--sheet` support for `mode8 anim --parts`.

### Changed

- Improved chroma-key isolation and the Godot 4 HUD templates.
- Python 3.11 or newer is now required. CI checks Studio, MCP, and static files in the built wheel.

### Fixed

- Studio re-rig of part-rigged assets after reload, the Bayer palette-swap payload, stroke flushing, WebSocket reconnects, and conflict banners.
- `interior_black` detection and `lint --fix` repair now use an 8-connected background. `--size` and `--colors` are validated as positive.
- HUD icon crop, layout, and timers, and the overlay template's first-frame delta.

### Security

- Blocked symlink escapes in frame generation and Studio asset access, and validated snapshot SHA-256 values before disk reads and restores.
- Wildcard `--host 0.0.0.0` binds now require LAN allowlisting (`--allow-host`).
- Made ComfyUI job status transitions atomic and scoped queue cancellation to each job.

## [0.4.0] - 2026-11-27

### Added

- **Mode 8 Studio** (`mode8 studio`): a localhost-only pixel editor and AI workbench with a palette-locked Canvas2D editor, Master / Draft / Parts / Pins / Frame override layers, live lint, onion skin, local ComfyUI generation, masked Repaint, and live file-watch sync with content-addressed undo / redo.

## [0.3.0] - 2026-11-27

### Added

- **Project format** (`mode8 init`, `mode8.toml`): provenance sidecars, an undo journal, and sparse non-destructive per-frame overrides.
- **Painted part maps** (`mode8 parts`) and part-label animation, draft auto-rigging, and pixel pinning.
- **Masked inpainting** (`mode8 inpaint`) that preserves pinned pixels, and style-locked cast batching (`mode8 cast`).
- **MCP server** (`mode8 mcp`) with inline PNG previews.
- **Aseprite** (`.ase` / `.aseprite`) reader and writer (`mode8 aseprite import|export`).
- **Autotiles** (`mode8 autotile`): 16- and 47-tile blob layouts, seam lint, Godot `TileSet.tres`, and Tiled `.tsx`.
- GitHub Actions CI.

## [0.2.0] - 2026-11-27

### Added

- Unified JSON output contracts and stable exit codes across subcommands.
- `mode8 doctor` (ComfyUI health and model checks) and `mode8 setup` (open-weight model bootstrapper).
- Data-driven animation rigs, palette-locked deterministic tiles, and bundled ComfyUI workflow templates (`kleinedit`, `zctrl`, `style`).
- `mode8 export` (packed atlas + JSON, Godot 4 `SpriteFrames.tres`, preview GIFs) and `mode8 verify`.

## [0.1.0] - 2026-11-27

### Added

- Initial release: draft-guided pixel-art generation (`mode8 draft`, `mode8 gen`), zero-boiling pixel-locked animation (`mode8 anim`), deterministic tiles (`mode8 tile`), sprite linting (`mode8 lint`), pre-quantization keying and palette snapping (`mode8 pixelize`), eight classic gothic palettes, and Godot 4 HUD and overlay templates.
