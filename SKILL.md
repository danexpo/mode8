---
name: mode8
description: Offline, agent-first, multi-genre pixel-art studio and pipeline — side-view sprites, top-down RPG characters, dialogue portraits, 2:1 isometric assets, widescreen cutscenes and title screens, inventory icons, and seamless tiles/textures — using draft-guided local diffusion (ComfyUI + FLUX.2 Klein 4B / Z-Image-Turbo), art-type profiles, adaptive chroma-keying, zero-boiling painted part-label animation, non-destructive overrides, deterministic palette-swap variants and VFX frames, palette-locked tiles/autotiles, import of existing sprite sheets / frame folders / Aseprite files, Aseprite & Godot 4 export (atlases, playable `.tscn` scenes with hitboxes, normal and emission maps), engine exports for PixiJS, Phaser 3, LÖVE, CSS sprites, indexed-palette PNGs and Unity (experimental), palette-locked 9-slice UI kits with Godot themes, a BMFont pixel font, genre starter projects, multi-layer sprite stacks with real Aseprite layers, foliage-safe emission presets, a project-aware MCP server, quantitative sprite linting, and an advisory pixel-art quality linter.
---

# Mode 8 - Agent Multi-Genre Pixel-Art Pipeline

Use `mode8` (CLI or `mode8 mcp`) whenever creating, updating, animating, exporting, or verifying 2D pixel art for a game or retro UI — in any genre: platformer sprites, top-down RPGs, dialogue portraits, 2:1 isometric assets, widescreen cutscenes and title screens, inventory icons, and seamless tiles/textures. Every command prints exactly one JSON object on stdout and exits with a stable code (see **The v1 Contract** below). Mode 8 1.0 freezes its surface under SemVer; `mode8 schema` is the machine-readable source of truth for every command, flag, MCP tool, Studio route, exit code, format and limit.

## The v1 Contract (Read Before Scripting Mode 8)

- **Source of truth:** run `mode8 schema` (or `mode8 schema --section cli|mcp|exit_codes|formats|project|http|limits`) instead of guessing flags or parameter names; the human-readable rendering is `docs/CONTRACT.md`. CLI flags are always the kebab-case of the MCP parameter / Studio body field for the same concept (`--project-root` ↔ `project_root`, `--layer-id` ↔ `layer_id`, `--formats` ↔ `formats`, `--source` ↔ `source`). Unknown arguments are refused, never ignored.
- **Envelope:** success → `{"ok": true, ...report}`; failure → `{"ok": false, "error": {"type", "msg", ...extras}}` on the CLI, in MCP results (plus `"tool"`), and in Studio HTTP bodies. Branch on `ok` and `error.type`, never on `msg` wording. `error` is only ever the envelope: a failure *inside* a successful report (a doctor probe, a job, a gen candidate) is `failure: {type, msg}` or `null`. Checks report a top-level `pass`.
- **Exit codes and how to react:**
  - `0` — done (`ok: true`, any `pass` is true). Continue.
  - `1` — the command ran but a check failed (`ok: true`, `pass: false`: lint, verify, `--quality-strict`, doctor, gen/inpaint/cast lint, ui / starter lint, setup download). Read `errors` / `issues` / `failed_assets` / `hints`, fix the art or the environment, re-run. Not a crash; do not retry unchanged. `mode8 doctor` exits `1` whenever ComfyUI is unreachable — then stay on the CPU-only commands (draft, tile, anim, export, recolor, fx, ui, font, import, lint, verify, layers, `init --template`).
  - `2` — your input is wrong; nothing was written. `UsageError` (bad command line: read `error.usage`), `InputError` (bad value: `error.param` names the option when known — fix that value), `NotFoundError` (a missing input file, project, asset, layer, job or palette: `error.path` / `error.asset` / `error.layer_id`; check the path or list assets first), `NothingToUndoError` / `NothingToRedoError` (check `can_undo` / `can_redo`). Never retry a `2` unchanged.
  - `3` — runtime / backend failure (IO, ComfyUI, `ConflictError`, `LayeredAssetError`, `ProjectVersionError`, unexpected). Report it; retry only transient backend errors (ComfyUI busy / restarting).
- **ConflictError** (exit 3, Studio 409, `error.conflict: true`, `expected_sha256`, `actual_sha256`, `path`): someone (usually the human in Studio) changed the file since you read it. Re-read the asset (`mode8_project_get_asset` / `mode8 layers list`), re-apply your edit on top of the new pixels, and write again with the new `master_sha256` as `expected_sha256`. Never drop `expected_sha256` to force a write.
- **LayeredAssetError** (`error.layered`, `layer_count`): edit a layer instead (`mode8_project_save_layer`); use `on_layers="flatten"` only on an explicit human request. **ProjectVersionError**: the project was written by a newer Mode 8 — tell the user to upgrade; never edit `mode8.toml`'s `version`.
- **Limits** (`mode8 schema --section limits`): created canvases are at most 1024 px per side (FX canvases 512), `--gif-scale` and `font --scale` at most 16, `--padding` at most 64, at most 256 frames per export / import, packed atlases at most 8192 px per side, `--fps` at most 60, `--n` at most 16 candidates, layer stacks at most 32 layers. Over a limit → `InputError` naming the parameter; choose a smaller value instead of retrying.
- **Stability:** everything in `mode8 schema` is stable except the `unity` export format and the quality `score` (both experimental). Minor releases only add keys / flags / tools, so ignore report keys you do not know.

## Core Principles (Do Not Violate)

1. **Pick the Art Type First:** Pass `--art-type` (`sprite`, `topdown`, `portrait`, `isometric`, `scene`, `icon`, `tile`) so the preset, size, background keying, outline, color metric, dithering, and tiling all start from the right defaults. Explicit flags override the profile.
2. **Draft-Guided Characters:** Never prompt diffusion blindly from text for characters, enemies, bosses, mechs, or ships. Start from a 1× pose draft (`mode8 draft`) so scale, silhouette, perspective, and facing are locked before generation. Portraits, isometric assets, scenes, title screens, icons, and seamless tiles default to text-to-image (`--art-type portrait|isometric|scene|icon|tile`) and need no draft (pass `--preset kleinedit --draft portrait_bust|isometric_block` if you want silhouette locking).
3. **Non-Black Interior Palettes + 1px Outer Outline:** Keep pure black (`#000000`) OUT of interior `.gpl` palettes (all 16 bundled palettes already do). Outlined art types add a crisp 1px `#000000` outer outline; force or drop it with `--outline-black` / `--no-outline-black`, and verify with `--check-interior-black`. Opaque art (`scene`, `portrait`, `tile`; `--bg opaque`) is never keyed or outlined.
4. **Never Diffuse Animation Frames Individually:** Per-frame diffusion causes head/palette "boiling". Generate ONE approved master sprite (`mode8 gen`), then run `mode8 anim` (with built-in rigs, `--rig-file`, or `--parts parts.png`) to generate pixel-locked, zero-boiling frames (`idle`, `walk_0..3`, `jump`, `windup`, `attack`, `hurt`, `run_0..3`, `charge_0..3`, `bob`, `flare`, `fire`, `thrust_0..1`, `bank_left/right`).
5. **Pre-Quantization Alpha Keying:** Always key the solid background (or corner backgrounds, `--bg corners`) *before* palette snapping (`mode8 pixelize` and `mode8 gen` enforce this automatically). Leave `mode8 gen --key-color auto` (the default) on: it picks the key color furthest from the palette — magenta, green, cyan, blue, yellow, or orange — and despills key-tinted edge pixels. Pin a color with `--key-color magenta` / `--key-color '#rrggbb'`, or pass `--no-despill`, only when you have a reason to.
6. **Lock the Palette:** Pass a bundled or project `--palette`, or `--colors N` for an auto-palette when no `.gpl` fits. Tune snapping with `--metric oklab|redmean` and `--dither none|bayer4|bayer2|checker`; make textures wrap with `--tile-x` / `--tile-y`.
7. **Respect Human Edits & Provenance:** In a `mode8.toml` project (`mode8 init`), keep hand-painted pixels intact via `--pins` during `mode8 inpaint` and keep sparse per-frame `overrides/` intact when re-rigging.
8. **Visual + Quantitative Verification:** Lint every sprite (`mode8 lint` / `mode8 verify`, add `--check-anim` for foot-plant drift and bbox jitter) AND inspect zoomed contact sheets (`--sheet`) or preview GIFs (`mode8 export --formats gif`) before shipping.
9. **Variants and Effects Are Deterministic:** Never re-diffuse a sprite to get a color variant or an effect. Use `mode8 recolor` for palette swaps (and its `--shader` export for runtime swaps in Godot 4) and `mode8 fx` for hit flashes, dissolves, spawns, explosions, and other VFX frames — both stay on the locked palette and keep the silhouette pixel-exact.
10. **Import, Don't Redraw:** Art that already exists (a sprite sheet or strip, a folder of frame PNGs, an `.ase` / `.aseprite` file) goes into the project with `mode8 import` — never regenerate it. The import keeps the pixels, names the frames, records the animations, and extracts a palette when none is given.
11. **Gameplay Data and Lighting Are Derived, Not Hand-Typed:** Get pivots, hurtboxes, hitboxes, and the playable Godot 4 scene from `mode8 export --formats ...,godot_scene`, and normal / emission maps from `--formats ...,normal,emission` or `mode8 maps`. Pass `--parts` (with `--master`) whenever a part map exists so boxes and bevels follow the painted parts.
12. **Co-Edit Projects Through the Journal:** When a `mode8.toml` project is open in Mode 8 Studio, edit it with the `mode8_project_*` MCP tools rather than writing files directly: read with `mode8_project_get_asset`, write with `mode8_project_save_master` passing `expected_sha256` so a concurrent human edit raises a conflict instead of being overwritten, and keep `respect_pins` on.
13. **Edit Layered Assets Per Layer, Never Through the Master:** If `mode8_project_get_asset` / `mode8_project_layers` shows a layer stack, `master.png` is derived (always the exact flatten of the stack). Inspect with `mode8_project_layers`, paint or add ONE layer with `mode8_project_save_layer` (pass `expected_sha256` and `expected_layer_sha256`), and init / rename / hide / reorder / delete / duplicate / merge / flatten with `mode8_project_edit_layers`. `mode8_project_save_master` on a layered asset raises `LayeredAssetError` by default (`on_layers="error"`); pass `on_layers="flatten"` only when the human explicitly wants the layers discarded. On the CLI use `mode8 layers ...`, never overwrite `master.png` or `layers/*.png` by hand.
14. **Export for the Target Engine, Don't Hand-Write Loaders' Data:** For PixiJS, Phaser 3, LÖVE, plain CSS, an indexed-palette PNG, or Unity, add the engine format to `mode8 export --formats` (or `formats` on `mode8_export`) instead of converting the atlas JSON yourself. Every engine shares the Godot scene's feet pivot (from `--master`, else the `idle` frame, else the first frame); check `pivot_clamped` in the `pixi` / `unity` report — frames listed there were too small for the pivot and had their anchor clamped into the frame. Tell the user `unity` is experimental (its `.meta` layout may change).
15. **UI, Fonts, and New Projects Are Generated, Not Diffused:** Make HUD / menu pieces with `mode8 ui` (`mode8_ui`) and in-game text with `mode8 font` (`mode8_font`); start a new game's art from `mode8 init DIR --template ...` (`mode8_project_init`) and then replace the placeholder masters with `mode8 gen --draft assets/<name>/draft.png` — never diffuse 9-slice frames or glyphs.
16. **Quality Checks Are Advisory:** Run `mode8 lint --quality` (or `quality=True` on `mode8_lint` / `mode8_verify`) after generation or hand edits and fix what it reports (`orphan_pixels`, `jaggies`, `ramp_harmony`). It never fails a build unless you pass `--quality-strict`; use that only when the user asks for a strict gate.

## Key Commands

```bash
# Project & diagnostics (or a ready-made genre starter: platformer, topdown, isometric, scifi)
mode8 init ./art-project
mode8 init --list-templates
mode8 init ./my-game --template platformer        # add --force to regenerate the starter assets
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

# Any genre in one command: --art-type supplies preset/size/bg/outline/metric/dither/tiling defaults
mode8 draft topdown_hero --palette snes_16bit_overworld --out drafts/hero_td.png
mode8 gen "16-bit top-down RPG hero, green tunic" --art-type topdown \
  --draft drafts/hero_td.png --palette snes_16bit_overworld --out assets/hero_td.png
mode8 gen "smiling innkeeper, warm candlelight" --art-type portrait \
  --palette cutscene_painterly_48 --out assets/innkeeper_portrait.png
mode8 gen "small cottage with a terracotta roof" --art-type isometric \
  --palette isometric_terracotta --out assets/cottage_iso.png
mode8 gen "ancient lighthouse on a cliff at sunset" --art-type scene \
  --size 480x270 --colors 32 --out assets/title_screen.png          # auto-palette, no .gpl
mode8 gen "blue mana potion in a round flask" --art-type icon \
  --palette vibrant_16 --out assets/icon_potion.png
mode8 gen "mossy cobblestone floor" --art-type tile --tile-x --tile-y \
  --palette snes_16bit_overworld --out assets/cobble_floor.png

# Painted parts & zero-boiling animations (part map in parts/, frames in assets/hero/)
mode8 parts assets/hero.png --rig humanoid --out parts/hero_parts.png
mode8 anim assets/hero.png --rig humanoid --parts parts/hero_parts.png \
  --facing right --out-dir assets/hero --prefix hero --sheet shots/hero_anim.png

# Deterministic palette-swap variants (+ Godot 4 palette-swap shader) & palette-locked VFX frames
mode8 recolor assets/hero --out-dir exports/hero_bone --target-palette nes_bone_knight
mode8 recolor assets/hero --out-dir exports/hero_swap --name hero --shader \
  --variants bone=nes_bone_knight,ember=nes_ember_beast   # hero_palettes.png + hero_palette_swap.gdshader/.tres
mode8 fx --kinds hitflash,dissolve,afterimage --source assets/hero.png --palette nes_crimson_hero \
  --out-dir assets/hero_fx --prefix hero --sheet shots/hero_fx.png
mode8 fx --kinds explosion,sparkle,slash_arc --palette nes_flame_prop --size 32x32 \
  --frame-count 6 --seed 7 --out-dir assets/fx

# Deterministic tiles, autotiles & engine export
mode8 tile sword --palette nes_master_gothic --out assets/sword.png
mode8 tile grass --palette snes_16bit_overworld --out assets/grass.png
mode8 autotile brick --palette nes_cobalt_brick --layout blob47 --out-dir exports/terrain
mode8 export assets/hero --out-dir exports --name hero --formats atlas,godot,gif
mode8 aseprite export assets/hero --out exports/hero.aseprite --palette nes_crimson_hero

# Engine exports: PixiJS, Phaser 3, LÖVE, CSS, indexed-palette PNG, Unity (experimental)
mode8 export assets/hero --out-dir exports/web --name hero \
  --formats pixi,phaser,love2d,css,indexed --palette nes_crimson_hero
mode8 export assets/hero --out-dir exports/unity --name hero \
  --formats unity --pixels-per-unit 16 --guid-namespace my-game

# 9-slice UI kit (PNG pieces + JSON margins + Godot StyleBoxTexture/Theme) and BMFont pixel font
mode8 ui --kinds all --palette nes_master_gothic --style bevel --out-dir exports/ui
mode8 ui --kinds panel --source exports/ui/ui_panel.png --margins 4,4,4,4 --out-dir exports/ui_edit
mode8 font --out-dir exports/font --name pixel --color '#f8f8f8' --outline '#000000' --scale 2

# Playable Godot 4 scene (pivot + hurtboxes + attack hitboxes) and 2D lighting maps
mode8 export assets/hero --out-dir exports --name hero \
  --formats atlas,godot,gif,godot_scene,normal,emission \
  --parts parts/hero_parts.png --master assets/hero.png --facing right
mode8 maps assets/hero.png --out-dir exports/hero_maps --parts parts/hero_parts.png   # per-sprite _n.png / _e.png
mode8 maps assets/lantern.png --out-dir exports/lantern_maps --emissive flame,#ffcc00 --emissive-exclude '#f0c8a0'

# Import existing art into a mode8.toml project (sheet/strip, frame folder, or .aseprite)
mode8 import sheets/slime_strip.png --project-root ./art-project --name slime --cell-size 16x16
mode8 import art/wolf.aseprite --project-root ./art-project --name wolf
mode8 import art/hero_frames --project-root ./art-project --name hero2 --palette nes_crimson_hero

# Layer stacks: keep Aseprite layers on import, edit one layer, export real Aseprite layers
mode8 import art/wolf.aseprite --project-root ./art-project --name wolf --layers keep
mode8 layers list --project-root ./art-project --asset wolf
mode8 layers add --project-root ./art-project --asset hero --image-path art/scar.png --name Scar   # flat hero -> base + layer-1
mode8 layers set --project-root ./art-project --asset hero --layer-id layer-1 --opacity 128 \
  --expected-sha256 <master_sha256>
mode8 aseprite export --project-root ./art-project --asset wolf --layered --out exports/wolf_layers.aseprite

# Lint (+ advisory quality checks), auto-fix, verify, MCP & interactive GUI
mode8 lint assets/hero.png --size 32x36 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --quality
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --quality-rules orphan_pixels,jaggies
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --exclude '*_sheet.png,*_atlas.png'
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --check-anim
mode8 lint assets/hero.png --palette nes_crimson_hero --fix --out assets/hero_fixed.png   # --fix rewrites IN PLACE without --out
mode8 mcp
mode8 studio ./art-project
```

*Godot 4 headless probe tip (`mode8 verify --godot-project ... --probe-scene ...`):* set `renderer/rendering_method="gl_compatibility"` in `project.godot` for `xvfb-run` compatibility, and emit `SYNC_CHECK frame=<N> dx=<float>` every N physics ticks plus in `_exit_tree()` (since `--quit-after 180` counts main-loop iterations).

The CLI has 26 subcommands: `init`, `draft`, `gen`, `inpaint`, `cast`, `parts`, `anim`, `tile`, `autotile`, `aseprite`, `lint`, `pixelize`, `export`, `ui`, `font`, `import`, `maps`, `recolor`, `fx`, `doctor`, `setup`, `verify`, `layers`, `mcp`, `studio`, `schema`.

Lint against the palette the sprite was made with (one palette per asset): `mode8 verify` on a folder of mixed-palette assets reports palette errors that are not real. `mode8 layers add --image-path` / `layers set --image-path` / `mode8_project_save_layer` need a PNG of exactly the asset's canvas size. `mode8 verify --check-anim` flags `foot_drift` on frames that leave the ground on purpose (`jump`, `hurt`); judge those by eye.

Contact sheets (`--sheet` on `gen`, `inpaint`, `anim`, `fx`) wrap into rows of at most 1600 px; `--sheet-cols N` (default 12) sets the columns (`sheet_cols` on `mode8_anim` / `mode8_fx`). Labels use a built-in 5×7 pixel font.

`mode8 gen` flags: `--art-type sprite|portrait|isometric|topdown|scene|icon|tile`, `--colors N` (auto-palette without a `.gpl`), `--metric oklab|redmean`, `--dither none|bayer4|bayer2|checker`, `--tile-x`, `--tile-y`, `--bg corners|opaque`, `--outline-black` / `--no-outline-black`, `--key-color auto|magenta|green|cyan|blue|yellow|orange|#rrggbb` (adaptive chroma-key, default `auto`), `--no-despill`.

`mode8 recolor <png-or-dir>... --out-dir DIR` flags: `--target-palette PALETTE`, `--source-palette PALETTE` (default: the sprites' own colors), `--color-map MAP.json` (`{"#rrggbb": "#rrggbb"}`), `--shader` (Godot 4 lookup texture + `palette_swap.gdshader` + `ShaderMaterial`; switch with the material's `variant_index`), `--variants name=palette[,...]`, `--name`, `--godot-res-prefix`.

`mode8 fx --kinds A,B --out-dir DIR` kinds: sprite-derived (need `--source master.png`) `hitflash`, `dissolve`, `spawn`, `shatter`, `afterimage`, `outline_pulse`; standalone (`--size WxH`) `impact`, `slash_arc`, `explosion`, `smoke_puff`, `sparkle`. Shared flags: `--palette`, `--frame-count N`, `--seed N`, `--prefix`, `--sheet`.

`mode8 import <source> --name ASSET` (`--project-root DIR`, default `.`, auto-initialized): `<source>` is a PNG sprite sheet / strip (`--cell-size WxH` or `--cols` / `--rows`, plus `--margin`, `--spacing`, `--keep-empty`; square strips auto-detect), a folder of frame PNGs (a leading `<ASSET>_` stripped from each stem, animations inferred from names), or an `.ase` / `.aseprite` file (tags → animations, fps from frame durations). Other flags: `--frame-names a,b,c`, `--master-frame` (default `idle`, else first), `--fps`, `--art-type`, `--layers keep|flatten` (Aseprite sources; default `flatten`, `keep` makes the master frame's layers the asset's layer stack), `--palette NAME` (otherwise a `.gpl` is extracted into `palettes/`; `#000000` is left out of that extracted `.gpl` because pure black is reserved for the 1px outer outline — the imported pixels themselves are not changed).

`mode8 export --formats` formats: `atlas`, `godot`, `gif` (the default three) plus opt-in `godot_scene` (`<name>.tscn`: `CharacterBody2D` + `AnimatedSprite2D` on a shared feet pivot, body collision, per-frame hurtboxes, and a `Hitbox` `Area2D` an `AnimationPlayer` enables only on active `attack` / `fire` / `cast` / `flare` / `slash` / `strike` frames; with `atlas` in the same export the pivot and per-frame boxes also land in the atlas JSON), `normal` (`<name>_atlas_n.png` + `<name>_lit.tres` `CanvasTexture`), and `emission` (`<name>_atlas_e.png` + `<name>_emission.gdshader` + `<name>_emission.tres`). Flags: `--parts`, `--master`, `--facing left|right`, `--bevel` (2.5), `--strength` (2.0), `--levels` (8), `--emissive` (see below), `--godot-res-prefix` (default `res://assets`: the `res://` folder the Godot `.tres` / `.tscn` files reference — copy the export there or set it to where the files will live).

Engine formats on `mode8 export --formats` (each always writes `<name>_atlas.png` + `<name>_atlas.json` too; reports sit under `result[<format>]` with `stability`): `pixi` → `<name>_pixi.json` (PixiJS v8 Spritesheet; per-frame `anchor` = feet pivot, which Pixi applies as each texture's `defaultAnchor`; per-animation `fps` / `loop` under `meta.mode8.animations`; load with `Assets.load("<name>_pixi.json")`), `phaser` → `<name>_phaser_atlas.json` (the atlas plus a per-frame feet `anchor` that Phaser applies as the frame's custom pivot / sprite origin) + `<name>_phaser_anims.json` (keys `<name>_<animation>`, `frameRate`, `repeat` `-1` loop / `0` one-shot; load with `this.load.atlas("<name>", "<name>_atlas.png", "<name>_phaser_atlas.json")` + `this.load.animation(key, "<name>_phaser_anims.json")` — the texture key must be the export name), `love2d` → `<name>.lua` (returns `{image, width, height, fps, pivot, order, frames, animations}`), `css` → `<name>.css` + `<name>_demo.html` (classes `.m8-<name>`, `.m8-<name>--<frame>`, `.m8-<name>--anim-<animation>`), `indexed` → `<name>_indexed.png` (mode `P`, index 0 transparent, palette order = `--palette`) + `<name>.hex` (fails on semi-transparent or off-palette pixels), `unity` (experimental) → `<name>_atlas.png.meta` (Sprite Multiple, point filter, Y-flipped rects, bottom-left custom pivots; `--pixels-per-unit` 1–4096, default 16; `--guid-namespace` seeds the GUIDs). Stable: everything except `unity`. Every output `--name` / `--prefix` must be 1–128 of `[A-Za-z0-9_.-]`, starting alphanumeric, without `..`; bad names, options, or palettes fail with `InputError` before anything is written. The PixiJS and Phaser outputs are verified against pinned engine builds in headless Chromium (`MODE8_CONFORMANCE=1`, `tests/conformance/`).

`mode8 ui --out-dir DIR` (`--kinds all` or `dialog_box,panel,button,slot_frame,health_bar`; `--style bevel|flat|rounded|scifi`; `--palette`; `--name ui`; `--formats png,json,godot`; `--size WxH`; `--sheet`; `--godot-res-prefix`) writes `<name>_<piece>.png` (button → `button_normal|hover|pressed|disabled`, health_bar → `health_bar_frame|fill`), `<name>_ui.json` (per-piece size, 9-slice `margins`, `content` insets, `min_size`), `<name>_<piece>_stylebox.tres`, and `<name>_theme.tres` (Godot `Theme` for `Panel`, `PanelContainer`, `PopupPanel`, `AcceptDialog`, `Button`, `ProgressBar`, plus `DialogBox` / `SlotFrame` type variations of `PanelContainer`). `--source PNG --margins L,T,R,B` (with `--kinds <piece>`) re-exports a hand-edited piece; `--size` / `--style` are rejected with `--source`.

`mode8 font --out-dir DIR` (`--name font` = BMFont face, `--color`, `--outline`, `--shadow` as `#rrggbb`, `--scale 1..16`, `--formats png,fnt,json`) writes the built-in 5×7 font (95 ASCII glyphs) as AngelCode BMFont text `<name>.fnt` + `<name>.png` + `<name>_font.json`; Godot 4, PixiJS (`Assets.load`), and LÖVE (`love.graphics.newFont`) load the `.fnt` directly.

`mode8 init DIR --template T` starters (all CPU-deterministic, each asset journaled as `create_asset` and lint-clean against the template palette, copied to `palettes/`): `platformer` (`nes_master_gothic`, UI `bevel`: `hero` knight + humanoid frames, `slime`, `brick`, `platform`, `stairs`, `torch`, `chest`, `heart`, `coin`), `topdown` (`snes_16bit_overworld`, `rounded`: `hero` + walk frames, `grass`, `dirt`, `water`, `cobble`, `tree`, `chest`, `signpost`), `isometric` (`isometric_terracotta`, `flat`: `block`, `tower`, `iso_tile`), `scifi` (`cyberpunk_neon`, `scifi`: `mech` + frames, `starfighter` + frames, `scifi_panel`, `energy_cell`). Every template adds `ui_dialog_box`, `ui_panel`, `ui_button`, `ui_slot_frame`, `ui_health_bar` assets (sidecar `ui: {kind, style, state, margins, content, min_size}`), the kit in `exports/ui/`, and the font in `exports/font/`. Draft-based assets keep `draft.png` + a placeholder master. Existing assets are reported under `skipped` unless `--force`; follow the report's `next` commands.

`mode8 maps <png-or-dir>... --out-dir DIR` writes per-sprite `<stem>_n.png` (pixel-quantized normal map; Godot / OpenGL Y-up convention) and `<stem>_e.png` (emission mask) with the same `--parts`, `--bevel`, `--strength`, `--levels`, `--emissive*` flags, plus `--name` (a single sprite → exactly `<name>_n.png` / `<name>_e.png`; several → `<name>_<stem>_n.png` / `_e.png`).

`--emissive` (on `export` and `maps`) picks what glows: presets `auto` (default; bright saturated accents, foliage-safe), `neon` (cool neon / magic hues), `flame` (warm fire, embers, gold), `none` (alone only), exact `#rrggbb` colors, or a union such as `neon,#ffcc00`. Tune presets with `--emissive-min-chroma` (OKLab, default 0.13) and `--emissive-min-lightness` (0–1, default 0.58), and keep colors dark with `--emissive-exclude '#rrggbb,...'`. Reports include `emissive_coverage`; an `emission_coverage_high` warning (>25% of opaque pixels) usually means the preset is catching skin, foliage, or UI — tighten the thresholds or exclude those colors. MCP: `emissive`, `emissive_min_chroma`, `emissive_min_lightness`, `emissive_exclude` on `mode8_export` / `mode8_maps`.

`mode8 lint` / `mode8 verify` quality flags: `--quality` (advisory `orphan_pixels`, `jaggies`, `ramp_harmony` warnings with pixel coordinates; pass result unchanged), `--quality-strict` (warnings exit `1`), `--quality-rules a,b` (subset; implies `--quality`). MCP: `quality`, `quality_rules` on `mode8_lint` / `mode8_verify`.

`mode8 layers <list|add|set|delete|reorder|merge-down|flatten> --project-root DIR --asset NAME` (max 32 layers; each op is one undoable journal entry; `master.png` is re-flattened every time): `add [--image-path PNG] [--name] [--layer-id ID] [--opacity 0-255] [--visible | --hidden] [--position top|bottom|above:ID|below:ID]` (a flat asset becomes a stack first), `set --layer-id ID [--image-path PNG] [--name] [--opacity] [--visible | --hidden] [--expected-layer-sha256]`, `delete --layer-id ID` (never the last), `reorder --order a,b,c` (all ids, bottom → top), `merge-down --layer-id ID`, `flatten` (drop the stack, keep the master). All take `--expected-sha256` and `--actor human|agent|cli`; edit reports carry `action` (`add`, `set`, `delete`, `reorder`, `merge_down`, `flatten` — the `mode8_project_edit_layers` vocabulary) and `layers list` reports `master_sha256`. `mode8 aseprite export --project-root DIR --asset NAME --layered --out FILE` writes the stack as real Aseprite layers (visibility, opacity, blend mode).

MCP tools (`mode8 mcp`, 28): pipeline `mode8_draft`, `mode8_gen`, `mode8_anim`, `mode8_tile`, `mode8_export`, `mode8_lint`, `mode8_pixelize`, `mode8_doctor`, `mode8_verify`, `mode8_check_animation`, `mode8_recolor`, `mode8_fx`, `mode8_import`, `mode8_maps`, `mode8_ui`, `mode8_font`; `mode8_export` `formats` also takes `pixi`, `phaser`, `love2d`, `css`, `indexed`, `unity`, with `palette` (indexed color table), `pixels_per_unit` and `guid_namespace` (unity); `mode8_ui` (`out_dir`, `kinds` string or list, `style`, `palette`, `name`, `formats`, `size`, or `source` + `margins` to re-export a hand-edited piece — `size` / `style` must then be omitted, `sheet`, `godot_res_prefix`); `mode8_font` (`out_dir`, `name`, `color`, `outline`, `shadow`, `scale`, `formats`); starter `mode8_project_init` (`project_root`, `template` `platformer|topdown|isometric|scifi`, `name`, `force`; returns `assets`, `skipped`, `next`); project co-editing `mode8_project_info`, `mode8_project_get_asset`, `mode8_project_create_asset`, `mode8_project_save_master`, `mode8_project_save_override`, `mode8_project_history`, `mode8_project_undo`, `mode8_project_redo` (journaled `agent` edits, `expected_sha256` conflict detection, shared undo/redo with the Studio); layers `mode8_project_layers` (stack bottom → top with per-layer `sha256`, `null` for a flat asset, plus master and per-layer previews), `mode8_project_save_layer` (`image_path`; omit `layer_id` to add one at `position` `top|bottom|above:<id>|below:<id>`, or pass `layer_id=<id>` to replace its pixels; optional `name`, `visible`, `opacity`, `expected_sha256`, `expected_layer_sha256`, `respect_pins`), `mode8_project_edit_layers` (`action` `init|set|reorder|delete|duplicate|merge_down|flatten`, with `layer_id`, `name`, `visible`, `opacity`, `order`, `expected_sha256`). `mode8_project_save_master` takes `on_layers` `error` (default: layered assets are refused with `LayeredAssetError`, `error.layered` / `error.layer_count`) or `flatten` (replace the master and drop the stack in one undoable entry).

Mode 8 Studio (`mode8 studio`) artist tools a human collaborator may use on the same project: Marquee Select & transform (`Q`: move, nudge, copy / cut / paste, flip, one undo step per commit), 3×3 Tiled Canvas (`T`: wrap painting, `Offset ½`, 1px wrap-shifts; automatic for `tile` assets), Pixel-Perfect 1px strokes (`Perfect`), ramp-aware Shade brush (`U`, right-drag lightens), Color Replace (palette `Replace`: secondary → primary), AI Style Reference / Auto-Colors / Background controls, Candidate Compare (pin, wipe divider, hold `\` to flash the master, `Δ N px`), a four-way backdrop cycle (`K`), a Live Palette Editor (Palette `Edit`: recolor, reorder, add or remove colors, `Save` to `palettes/<name>.gpl` — bundled palettes fork to `<name>_custom` — or `Save & Apply` to remap the open asset), a Ramp Builder (`+ Ramp`: a 4-step hue-shifted shading ramp around any color), `.gpl` / `.hex` palette `Import` (button or drag-and-drop; pure black is dropped), a non-destructive Live Swap `Preview` of any palette on the canvas before `Swap`, a Layers panel (eye toggle, double-click rename, opacity, add / duplicate / delete / up / down / merge / flatten, with a confirmation before flattening), an atomic `Offset ½` that shifts master, layers, pins, and parts as one undo step, a `Quality checks` lint toggle, an emission preset selector, opt-in Export checkboxes for `Aseprite` (plus `<name>_layers.aseprite` for layered assets), `Godot Scene`, `Normal Map`, and `Emission Map`, engine-format groups (Godot; Web: PixiJS, Phaser, CSS; Other: LÖVE, Indexed PNG, Unity — experimental) with an indexed-palette picker and a pixels-per-unit field (text exports such as `.lua`, `.css`, `_demo.html`, `.meta`, `.hex`, `.fnt` download as plain-text attachments), and a `UI Kit` option in the New Asset dialog (kind + style; the asset sidecar records `ui: {kind, style, state, margins, ...}`). Layer edits a human makes in the Studio show up in `mode8_project_layers` and the shared journal. Palettes saved or imported in the Studio are ordinary project palettes in `palettes/<name>.gpl`: Studio, MCP project tools and `mode8 import --palette` find them by name, but other CLI `--palette` flags take a bundled palette name or a file path, so pass `--palette palettes/<name>.gpl`.

Art types (default size · preset): `sprite` (32×36 · kleinedit), `topdown` (32×32 · kleinedit), `portrait` (64×64 · style), `isometric` (64×64 · style), `scene` (320×180 · style), `icon` (24×24 · style), `tile` (64×64 · style, wraps X+Y).

Available archetypes: `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `adventurer_right`, `adventurer_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `slime`, `shrine`, `topdown_hero`, `portrait_bust`, `isometric_block`, `isometric_tower`, `mech_right`, `mech_left`, `starfighter`.
Available rigs (`mode8 anim --rig`): `humanoid`, `quadruped`, `boss_quadruped`, `flyer`, `topdown`, `mech`, `vehicle`.
Available tile kinds: `brick`, `platform`, `stair_up`, `stair_down`, `sconce`, `torch`, `gate`, `signpost`, `crate`, `chest`, `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `hud_portrait`, `grass`, `dirt`, `water`, `cobble`, `scifi_panel`, `iso_tile`, `tree`, `coin`, `energy_cell`.
Bundled palettes (pass by short name or path):
- 16-bit SNES: `snes_16bit_overworld` (32) · Cozy Pastel: `cozy_pastel_rpg` (24) · Cyberpunk Neon: `cyberpunk_neon` (24) · Game Boy DMG: `gameboy_dmg` (4)
- 1-Bit Monochrome: `monochrome_1bit` (2) · Vibrant 16: `vibrant_16` (16) · Cutscene Painterly 48: `cutscene_painterly_48` (48) · Isometric Terracotta: `isometric_terracotta` (24)
- Classic NES Gothic: `nes_crimson_hero`, `nes_cobalt_brick`, `nes_ember_beast`, `nes_bone_knight`, `nes_flame_prop`, `nes_gilded_boss`, `nes_master_gothic`, `nes_midnight_bg`
