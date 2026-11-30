---
name: mode8
description: Offline, agent-first, multi-genre pixel-art studio and pipeline — side-view sprites, top-down RPG characters, dialogue portraits, 2:1 isometric assets, widescreen cutscenes and title screens, inventory icons, and seamless tiles/textures — using draft-guided local diffusion (ComfyUI + FLUX.2 Klein 4B / Z-Image-Turbo), art-type profiles, adaptive chroma-keying, zero-boiling painted part-label animation, non-destructive overrides, deterministic palette-swap variants and VFX frames, palette-locked tiles/autotiles, import of existing sprite sheets / frame folders / Aseprite files, Aseprite & Godot 4 export (atlases, playable `.tscn` scenes with hitboxes, normal and emission maps), engine exports for PixiJS, Phaser 3, LÖVE, CSS sprites, indexed-palette PNGs and Unity (experimental), palette-locked 9-slice UI kits with Godot themes, a BMFont pixel font, multi-layer sprite stacks with real Aseprite layers, foliage-safe emission presets, genre starter projects that run in Godot 4, a project-aware MCP server, quantitative sprite linting with measured quality gates, and an advisory pixel-art quality linter.
---

# Mode 8 - Agent Multi-Genre Pixel-Art Pipeline

Use `mode8` (CLI or `mode8 mcp`) whenever creating, updating, animating, exporting, or verifying 2D pixel art for a game or retro UI — in any genre: platformer sprites, top-down RPGs, dialogue portraits, 2:1 isometric assets, widescreen cutscenes and title screens, inventory icons, and seamless tiles/textures. Piped or redirected (the usual case when an agent runs it), every command prints exactly one JSON object on stdout and exits with a stable code (see **The v1 Contract** below); on a terminal it prints a short human summary instead. `mode8 schema` is the machine-readable source of truth for every command, flag, MCP tool, Studio route, exit code, format and limit.

## The v1 Contract (Read Before Scripting Mode 8)

- **Output format:** a human summary when stdout is a terminal, the JSON envelope when it is piped or redirected. If your shell gives the command a terminal (a PTY), add `--json` anywhere on the line or set `MODE8_FORMAT=json`; never parse the human summary. `--json` and `--human` are mutually exclusive, and the old `--format` is a usage error.
- **Names:** `mode8 list palettes|archetypes|tiles|rigs|templates|art-types|fx|materials` prints every name a flag accepts (bare `mode8 list` prints the counts). Use it instead of guessing a palette, archetype, tile kind, rig or material name.
- **Source of truth:** run `mode8 schema` (or `mode8 schema --section cli|mcp|exit_codes|formats|project|http|limits`) instead of guessing flags or parameter names; the human-readable rendering is `docs/CONTRACT.md`. CLI flags are always the kebab-case of the MCP parameter / Studio body field for the same concept (`--project-root` ↔ `project_root`, `--layer-id` ↔ `layer_id`, `--formats` ↔ `formats`, `--source` ↔ `source`). Unknown arguments are refused, never ignored.
- **Envelope:** success → `{"ok": true, ...report}`; failure → `{"ok": false, "error": {"type", "msg", ...extras}}` on the CLI, in MCP results (plus `"tool"`), and in Studio HTTP bodies. Branch on `ok` and `error.type`, never on `msg` wording. `error` is only ever the envelope: a failure *inside* a successful report (a doctor probe, a job, a gen candidate) is `failure: {type, msg}` or `null`. Checks report a top-level `pass`.
- **Exit codes and how to react:**
  - `0` — done (`ok: true`, any `pass` is true). Continue.
  - `1` — the command ran but a check failed (`ok: true`, `pass: false`: lint, verify, `--quality-strict`, doctor, gen/inpaint/cast lint, ui / starter lint, setup download). Read `errors` / `issues` / `failed_assets` / `hints`, fix the art or the environment, re-run. Not a crash; do not retry unchanged. `mode8 doctor` exits `1` whenever ComfyUI is unreachable — then stay on the CPU-only commands (draft, tile, anim, export, recolor, fx, ui, font, import, lint, verify, layers, `init --template`).
  - `2` — your input is wrong; nothing was written. `UsageError` (bad command line: read `error.usage`; a retired flag such as `--format`, `lint --min-iou` or `gen --strength` names its replacement in `error.suggestions` / `error.hint`), `InputError` (bad value: `error.param` names the option when known, `error.suggestions` lists close matches and `error.hint` the fix — apply it), `NotFoundError` (a missing input file, project, asset, layer, job or palette: `error.path` / `error.asset` / `error.layer_id`; check the path or list assets first), `AssetExistsError` (creating / importing an asset whose name is taken: `error.asset`, `error.path`; pick another name or edit the existing asset; Studio 409), `NothingToUndoError` / `NothingToRedoError` (check `can_undo` / `can_redo`). Never retry a `2` unchanged.
  - `3` — runtime / backend failure (IO, ComfyUI, `ConflictError`, `LayeredAssetError`, `ProjectVersionError`, unexpected). Report it; retry only transient backend errors (ComfyUI busy / restarting).
- **BackendError** (exit 3): ComfyUI is unreachable, or stopped answering before any `gen` candidate finished.
  - `error.hint` says what to do. `error.start_command` is the command that starts ComfyUI, and `error.log_path` (when known) is its log.
  - `gen` renders candidates one at a time and retries each once if ComfyUI answers again within `--backend-wait` seconds (default 30).
  - If at least one candidate finished, the run succeeds with those candidates and a warning (`failed_candidates[].failure.type == "BackendError"`).
  - React: run `mode8 doctor`, tell the user to start ComfyUI (quote `start_command`), and retry once. Otherwise stay on the CPU-only commands.
  - Ctrl-C exits 130 with a `KeyboardInterrupt` envelope.
- **ConflictError** (exit 3, Studio 409, `error.conflict: true`, `expected_sha256`, `actual_sha256`, `path`): someone (usually the human in Studio) changed the file since you read it. Re-read the asset (`mode8_project_get_asset` / `mode8 layers list`), re-apply your edit on top of the new pixels, and write again with the new `master_sha256` as `expected_sha256`. Never drop `expected_sha256` to force a write.
- **LayeredAssetError** (`error.layered`, `layer_count`): edit a layer instead (`mode8_project_save_layer`); use `on_layers="flatten"` only on an explicit human request. **ProjectVersionError**: the project was written by a newer Mode 8 — tell the user to upgrade; never edit `mode8.toml`'s `version`.
- **Limits** (`mode8 schema --section limits`): created canvases are at most 1024 px per side (FX canvases 512), `--gif-scale` and `font --scale` at most 16, `--padding` at most 64, at most 256 frames per export / import, packed atlases at most 8192 px per side, `--fps` at most 60, `--n` at most 16 candidates, layer stacks at most 32 layers. Over a limit → `InputError` naming the parameter; choose a smaller value instead of retrying.
- **Stability:** everything in `mode8 schema` is stable except the `unity` export format and the quality `score` (both experimental). The envelope, exit codes and one-name-per-concept rule never change; ignore report keys you do not know (new ones get added). The exact pixels Mode 8 draws are not part of the contract.

## Core Principles (Do Not Violate)

1. **Pick the Art Type First:** Pass `--art-type` so the preset, size, color count, background keying and outline all start from the right defaults; explicit flags override the profile.
   - `sprite` 64×72, `topdown` 48×48, `portrait` 96×96, `isometric` 96×96, `scene` 240×135, `icon` 32×32.
   - `--size` is the size to aim for: finer art is reduced to it, never upsampled.
   - There is no `--art-type tile`: make terrain with `mode8 tile` / `mode8 autotile` (procedural, seamless, with variants).
   - Draft-guided runs use two passes by default (repaint, reduce, then a clean-up pass on the target grid); `--passes 1` is faster but softer.
   - For a matching set of inventory icons use `mode8 icons --out-dir DIR` instead of separate `gen` runs.
2. **Draft-Guided Characters:** Never prompt diffusion blindly from text for characters, enemies, bosses, mechs, or ships.
   - Start from a shaded pose blockout (`mode8 draft <archetype>`: side-view humanoids are 64×72), or turn a concept image into one with `mode8 draft --source concept.png --size WxH`. Scale, silhouette, perspective, and facing are then locked before generation.
   - `gen --draft` defaults its `--size` to the draft's size.
   - **Describe the subject only** in the prompt ("knight in a crimson cloak with a steel helmet"), not the style or "pixel art". `gen` wraps a draft-guided prompt in its repaint instruction; `--prompt-mode raw` sends the prompt as written.
   - Portraits, isometric assets, scenes, title screens, and icons default to text-to-image (`--art-type portrait|isometric|scene|icon`) and need no draft. Pass `--preset kleinedit --draft` with a `portrait_bust` / `isometric_block` draft if you want the pose locked.
3. **Non-Black Interior Palettes + 1px Outer Outline:** Keep pure black (`#000000`) OUT of interior `.gpl` palettes (all 16 bundled palettes already do).
   - `gen` adds a 1px outline only where the art has none, in its darkest color. `--outline-black` draws it in `#000000`; `--no-outline-black` never adds one.
   - Verify with `--check-interior-black`.
   - Opaque art (`scene`, `portrait`; `--bg opaque`) is never keyed or outlined.
4. **Never Diffuse Animation Frames Individually:** Per-frame diffusion causes head/palette "boiling". Generate ONE approved master sprite (`mode8 gen`), then run `mode8 anim` (with built-in rigs, `--rig-file`, or `--parts parts.png`) to generate pixel-locked, zero-boiling frames (`idle`, `walk_0..3`, `jump`, `windup`, `attack`, `hurt`, `run_0..3`, `charge_0..3`, `bob`, `flare`, `fire`, `thrust_0..1`, `bank_left/right`).
5. **Pre-Quantization Alpha Keying:** `mode8 gen` and `mode8 pixelize` find each render's own pixel grid, then key the measured background (including enclosed gaps such as between the legs) *before* clustering colors. Baked ground shadows and frames are removed.
   - Leave `mode8 gen --key-color auto` (the default) on. It picks the key color furthest from the palette (magenta, green, cyan, blue, yellow, or orange) and despills key-tinted edge pixels.
   - Pin a color with `--key-color magenta` / `--key-color '#rrggbb'`, or pass `--no-despill`, only when you have a reason to.
6. **Lock the Palette:** Pass a bundled or project `--palette` (`mode8 list palettes`); inside a `mode8.toml` project, `--palette` defaults to the project's `default_palette`.
   - `gen` clusters the render's colors in OKLab and maps the clusters onto the palette. The report's `palette_fit` says how well the palette holds them.
   - With no `--palette` and no `--colors`, `gen` builds an auto palette: 16 colors for sprite / topdown / icon, 24 for isometric, 32 for portrait, 48 for scene. `--colors N` sets the count.
   - Defaults are `--metric oklab` and `--dither none`. A requested dither lands only on smooth gradients, so ask for one only when the user wants that look.
   - Make backdrops wrap with `--tile-x` / `--tile-y`.
7. **Respect Human Edits & Provenance:** In a `mode8.toml` project (`mode8 init`), keep hand-painted pixels intact via `--pins` during `mode8 inpaint` and keep sparse per-frame `overrides/` intact when re-rigging.
8. **Visual + Quantitative Verification:** Lint every sprite (`mode8 lint` / `mode8 verify`; add `--check-anim` for foot-plant drift and bbox jitter, whose limits scale with the frame height) AND inspect zoomed contact sheets (`--sheet`) or preview GIFs (`mode8 export --formats gif`, one GIF per animation) before shipping.
   - `gen` ranks and gates candidates with measured quality rules: `grid`, `fidelity`, `palette_fit`, `orphan_ratio`, `dither`, `color_budget`, `key_residue`, `frame_border`, `double_outline`, `subject_fill`, `ground_shadow`.
   - The report's `pass`, `lint_errors` and each candidate's `failed_rules` name what failed, and the review sheet labels each candidate with its first failing rule. Fix the cause (draft, prompt, palette, size) rather than re-rolling seeds blindly.
   - `mode8 lint --art-type <type>` applies the same rules to any sprite, and `--dither-ok` allows an intended dither pattern.
   - **`pose_match`** (0..1) is how well the result's silhouette matches `--draft`. It is advisory: report it, but it fails nothing unless you pass `--min-pose-match X` (`gen` or `lint`; MCP `min_pose_match`). `lint --min-iou` is gone.
9. **Variants and Effects Are Deterministic:** Never re-diffuse a sprite to get a color variant or an effect. Use `mode8 recolor` for palette swaps (and its `--shader` export for runtime swaps in Godot 4) and `mode8 fx` for hit flashes, dissolves, spawns, explosions, and other VFX frames — both stay on the locked palette and keep the silhouette pixel-exact.
10. **Import, Don't Redraw:** Art that already exists (a sprite sheet or strip, a folder of frame PNGs, an `.ase` / `.aseprite` file) goes into the project with `mode8 import` — never regenerate it. The import keeps the pixels, names the frames, records the animations, and extracts a palette when none is given.
11. **Gameplay Data and Lighting Are Derived, Not Hand-Typed:** Get pivots, hurtboxes, hitboxes, and the playable Godot 4 scene from `mode8 export --formats ...,godot_scene`, and normal / emission maps from `--formats ...,normal,emission` or `mode8 maps`. Pass `--parts` (with `--master`) whenever a part map exists so boxes and bevels follow the painted parts.
12. **Co-Edit Projects Through the Journal:** When a `mode8.toml` project is open in Mode 8 Studio, edit it with the `mode8_project_*` MCP tools rather than writing files directly: read with `mode8_project_get_asset`, write with `mode8_project_save_master` passing `expected_sha256` so a concurrent human edit raises a conflict instead of being overwritten, and keep `respect_pins` on.
13. **Edit Layered Assets Per Layer, Never Through the Master:** If `mode8_project_get_asset` / `mode8_project_layers` shows a layer stack, `master.png` is derived (always the exact flatten of the stack). Inspect with `mode8_project_layers`, paint or add ONE layer with `mode8_project_save_layer` (pass `expected_sha256` and `expected_layer_sha256`), and init / rename / hide / reorder / delete / duplicate / merge / flatten with `mode8_project_edit_layers`. `mode8_project_save_master` on a layered asset raises `LayeredAssetError` by default (`on_layers="error"`); pass `on_layers="flatten"` only when the human explicitly wants the layers discarded. On the CLI use `mode8 layers ...`, never overwrite `master.png` or `layers/*.png` by hand.
14. **Export for the Target Engine, Don't Hand-Write Loaders' Data:** For PixiJS, Phaser 3, LÖVE, plain CSS, an indexed-palette PNG, or Unity, add the engine format to `mode8 export --formats` (or `formats` on `mode8_export`) instead of converting the atlas JSON yourself. Every engine shares the Godot scene's feet pivot (from the `idle` frame, else `--master`, else the first frame); check `pivot_clamped` in the `pixi` / `unity` report — frames listed there were too small for the pivot and had their anchor clamped into the frame. Tell the user `unity` is experimental (its `.meta` layout may change).
15. **UI, Fonts, and New Projects Are Generated, Not Diffused:** Make HUD / menu pieces with `mode8 ui` (`mode8_ui`) and in-game text with `mode8 font` (`mode8_font`); never diffuse 9-slice frames or glyphs.
    - Start a new game from `mode8 init DIR --template platformer|topdown|isometric|scifi` (`mode8_project_init`). It writes finished, palette-locked art plus a runnable Godot 4 project in `godot/` (`main.tscn`, `player.gd`, exports under `godot/art/`), a `README.md` and a `preview.png`.
    - Follow the report's `next` commands from the project root: open in Godot with `godot -e --path godot`, edit with `mode8 studio .`, re-export the hero into `godot/art/<hero>`, and repaint it with `mode8 gen --draft assets/<hero>/draft.png`.
    - Check the scene with `mode8 verify --godot-project godot --render-scene res://main.tscn`.
16. **Quality Checks Are Advisory:** Run `mode8 lint --quality` (or `quality=True` on `mode8_lint` / `mode8_verify`) after generation or hand edits and fix what it reports (`orphan_pixels`, `jaggies`, `ramp_harmony`). It never fails a build unless you pass `--quality-strict`; use that only when the user asks for a strict gate. (The measured `--art-type` rules of principle 8 do fail.)
17. **Godot Paths Are Relative:** Every Godot `.tres` / `.tscn` Mode 8 writes references its PNGs relative to itself, so an export folder can be copied anywhere under `res://`. Textures are wrapped in nearest-filtered `CanvasTexture`s and stay crisp in any project. Pass `--godot-res-prefix res://some/folder` only when the user needs absolute paths.

## Key Commands

```bash
# Project & diagnostics (or a ready-made genre starter: platformer, topdown, isometric, scifi)
mode8 init ./art-project
mode8 init --list-templates
mode8 init ./my-game --template platformer        # add --force to regenerate the starter assets
godot -e --path ./my-game/godot                    # Godot 4: the starter's runnable project (imports the art on first open)
mode8 list palettes                                # also: archetypes, tiles, rigs, templates, art-types, fx, materials
mode8 doctor --preset kleinedit                    # ComfyUI URL: --comfy-url > COMFY_URL > mode8.toml comfy_url > http://127.0.0.1:8188
mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit --dry-run

# Draft -> Draft-guided master -> Masked inpaint / Style-locked cast
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png          # 64x72 shaded blockout
mode8 draft --source concept.png --size 64x72 --out drafts/hero2.png             # a draft from any concept image
mode8 gen "knight in a crimson cloak with a steel helmet and a sword" \
  --preset kleinedit --draft drafts/hero.png --palette nes_crimson_hero \
  --n 3 --keep-candidates shots/cands --sheet shots/hero_sheet.png --out assets/hero.png
mode8 inpaint assets/hero.png "horned helmet" --mask masks/helm.png --pins pins/hero.png \
  --palette nes_crimson_hero --out assets/hero.png
mode8 cast cast.json --out-dir exports/cast

# Any genre in one command: --art-type supplies preset/size/colors/bg/outline defaults
mode8 draft topdown_hero --palette snes_16bit_overworld --out drafts/hero_td.png
mode8 gen "young adventurer in a green tunic" --art-type topdown \
  --draft drafts/hero_td.png --palette snes_16bit_overworld --out assets/hero_td.png
mode8 gen "smiling innkeeper in warm candlelight" --art-type portrait \
  --out assets/innkeeper_portrait.png                                 # 96x96, auto 32-color palette
mode8 gen "small cottage with a terracotta roof" --art-type isometric \
  --palette isometric_terracotta --out assets/cottage_iso.png
mode8 gen "ancient lighthouse on a cliff at sunset" --art-type scene \
  --size 480x270 --colors 32 --out assets/title_screen.png          # auto palette, no .gpl
mode8 gen "blue mana potion in a round flask" --art-type icon \
  --palette vibrant_16 --out assets/icon_potion.png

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
mode8 tile grass --palette snes_16bit_overworld --size 32x32 --variants 3 --out assets/grass.png   # grass.png, grass_v1.png, grass_v2.png
mode8 tile ground_top --palette nes_master_gothic --out assets/ground_top.png                    # side-view platformer ground
mode8 autotile grass --palette snes_16bit_overworld --layout blob47 --out-dir exports/terrain
mode8 export assets/hero --out-dir exports --name hero --formats atlas,godot,gif
mode8 aseprite export assets/hero --out exports/hero.aseprite --palette nes_crimson_hero

# Engine exports: PixiJS, Phaser 3, LÖVE, CSS, indexed-palette PNG, Unity (experimental)
mode8 export assets/hero --out-dir exports/web --name hero \
  --formats pixi,phaser,love2d,css,indexed --palette nes_crimson_hero
mode8 export assets/hero --out-dir exports/unity --name hero \
  --formats unity --pixels-per-unit 16 --guid-namespace my-game

# 9-slice UI kit (PNG pieces + JSON margins + Godot StyleBoxTexture/Theme with the pixel font) and BMFont pixel font
mode8 ui --kinds all --palette nes_master_gothic --style bevel --out-dir exports/ui
mode8 ui --kinds all --palette nes_master_gothic --materials body=stone,accent=gold --out-dir exports/ui_stone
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
mode8 lint assets/hero.png --size 64x72 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --art-type sprite              # + the measured quality-bar rules
mode8 lint assets/hero.png --palette nes_crimson_hero --quality
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --quality-rules orphan_pixels,jaggies
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --exclude '*_sheet.png,*_atlas.png'
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --check-anim --include-root   # frames loose in assets/hero/
mode8 lint assets/hero.png --palette nes_crimson_hero --fix --out assets/hero_fixed.png   # --fix rewrites IN PLACE without --out
mode8 mcp
mode8 studio ./art-project
```

*Godot 4 render check:* `mode8 verify --godot-project godot --render-scene res://main.tscn [--render-golden frame.png]` renders a scene headless and saves (or compares) the frame (report `godot_render`). *Headless probe tip (`mode8 verify --godot-project ... --probe-scene ...`):* set `renderer/rendering_method="gl_compatibility"` in `project.godot` for `xvfb-run` compatibility, and emit `SYNC_CHECK frame=<N> dx=<float>` every N physics ticks plus in `_exit_tree()` (since `--quit-after 180` counts main-loop iterations).

The CLI has 27 subcommands: `init`, `draft`, `gen`, `inpaint`, `cast`, `parts`, `anim`, `tile`, `autotile`, `aseprite`, `lint`, `pixelize`, `export`, `ui`, `font`, `import`, `maps`, `recolor`, `fx`, `doctor`, `setup`, `verify`, `layers`, `list`, `mcp`, `studio`, `schema`. `mode8 help <command>` (or `<command> --help`) shows its flags and an example.

Lint against the palette the sprite was made with (one palette per asset): `mode8 verify` on a folder of mixed-palette assets reports palette errors that are not real. `mode8 layers add --image-path` / `layers set --image-path` / `mode8_project_save_layer` need a PNG of exactly the asset's canvas size. `mode8 verify` walks `--assets-dir` recursively, and checking nothing (no sprites, or `--check-anim` with no folder of 2+ frames) is an `InputError` (exit 2) that names the fix, e.g. `--include-root` when the frames sit loose in that folder. `--check-anim` compares grounded animations against the `idle` feet; airborne ones (`jump`, `fall`, `hurt`, `hit`, `knockback`) are checked for horizontal drift only and the skipped vertical check is listed in `skipped_checks`; pose animations (`attack`, `fire`, `cast`, ...) skip the width check. The foot-drift / bbox-jitter limits scale with the frame height (2/4 px at 36 px, 4/8 px at 72 px; `limits_scaled` in the report) unless you pass `--max-foot-drift` / `--max-bbox-jitter`. Frames dropped by `--exclude` are listed in `excluded`.

Contact sheets (`--sheet` on `gen`, `inpaint`, `anim`, `fx`) wrap into rows of at most 1600 px; `--sheet-cols N` (default 12) sets the columns (`sheet_cols` on `mode8_anim` / `mode8_fx`). Labels use the built-in 5×9 pixel font; a failed `gen` candidate is labelled with the first rule it failed.

`mode8 gen` flags:
- `--art-type sprite|portrait|isometric|topdown|scene|icon`
- `--preset kleinedit|style`: `kleinedit` requires `--draft`, and is refused before ComfyUI is contacted without one (`error.param: "draft"`).
- `--size WxH` (default: the draft's size, else the art type's).
- `--palette` (clusters mapped onto it) / `--colors N` (cluster count; with neither, an auto palette).
- `--prompt-mode auto|raw`, `--min-pose-match 0..1`.
- `--metric oklab|redmean` (default `oklab`), `--dither none|bayer4|bayer2|checker` (default `none`).
- `--tile-x`, `--tile-y`, `--bg transparent|fill|keep` (portraits default to `fill`), `--passes 1|2` (default 2 with a draft).
- `--outline-black` / `--no-outline-black`.
- `--key-color auto|magenta|green|cyan|blue|yellow|orange|#rrggbb` (adaptive chroma-key, default `auto`), `--no-despill`.
- `--n 1..16`, `--seed`, `--ref`, `--backend-wait S`, `--keep-candidates DIR`, `--sheet`.

The report adds `native_size`, `block`, `reduction`, `grid_fit`, `palette_fit`, `fidelity`, `pose_match`, `outline_added` and per-candidate `failed_rules`; a reduction of more than 2:1 is warned about (aim `--size` closer to the art).

`mode8 recolor <png-or-dir>... --out-dir DIR` flags: `--target-palette PALETTE`, `--source-palette PALETTE` (ramps mapped ramp to ramp; default: the sprites' own colors, each mapped by lightness to the closest target hue, so the light-to-dark order is kept), `--color-map MAP.json` (`{"#rrggbb": "#rrggbb"}`), `--shader` (Godot 4 lookup texture + `palette_swap.gdshader` + `ShaderMaterial`; switch with the material's `variant_index`), `--variants name=palette[,...]`, `--name`, `--godot-res-prefix`.

`mode8 fx --kinds A,B --out-dir DIR` kinds: sprite-derived (need `--source master.png`) `hitflash`, `dissolve`, `spawn`, `shatter`, `afterimage`, `outline_pulse`; standalone (`--size WxH`) `impact`, `slash_arc`, `explosion`, `smoke_puff`, `sparkle`. Shared flags: `--palette`, `--frame-count N`, `--seed N`, `--prefix`, `--sheet`.

`mode8 import <source> --name ASSET` (`--project-root DIR`, default `.`, auto-initialized): `<source>` is a PNG sprite sheet / strip (`--cell-size WxH` or `--cols` / `--rows`, plus `--margin`, `--spacing`, `--keep-empty`; square strips auto-detect), a folder of frame PNGs (a leading `<ASSET>_` stripped from each stem, animations inferred from names), or an `.ase` / `.aseprite` file (tags → animations, fps from frame durations). Other flags: `--frame-names a,b,c`, `--master-frame` (default `idle`, else first), `--fps`, `--art-type`, `--layers keep|flatten` (Aseprite sources; default `flatten`, `keep` makes the master frame's layers the asset's layer stack), `--palette NAME` (otherwise a `.gpl` is extracted into `palettes/`; `#000000` is left out of that extracted `.gpl` because pure black is reserved for the 1px outer outline — the imported pixels themselves are not changed).

`mode8 export --formats` formats: `atlas`, `godot`, `gif` (the default three) plus opt-in `godot_scene` (`<name>.tscn`: `CharacterBody2D` + `AnimatedSprite2D` on a shared feet pivot, body collision, per-frame hurtboxes, and a `Hitbox` `Area2D` an `AnimationPlayer` enables only on active `attack` / `fire` / `cast` / `flare` / `slash` / `strike` frames; with `atlas` in the same export the pivot and per-frame boxes also land in the atlas JSON), `normal` (`<name>_atlas_n.png` + `<name>_lit.tres` `CanvasTexture` + `<name>_lit_frames.tres`), and `emission` (`<name>_atlas_e.png` + `<name>_emission.gdshader` + `<name>_emission.tres`). `gif` writes one `<name>_<anim>.gif` per animation plus `<name>.gif` (the idle loop); `--gif-transparent` keeps transparency.

Export flags:
- `--parts`, `--master`, `--facing left|right`.
- `--scene-kind auto|character|static|sprite`: a `character` scene autoplays `idle`, has its body fitted to the feet, and gets `mode8_actor.gd` unless `--no-actor-script`.
- `--bevel` (default `auto`), `--relief` (2.0), `--strength` (2.0), `--levels` (8).
- `--emissive` (see below).
- `--godot-res-prefix` (default unset: paths relative to each `.tres` / `.tscn`, so the export folder works anywhere in a Godot project; `res://some/folder` writes absolute paths).

Engine formats on `mode8 export --formats` (each always writes `<name>_atlas.png` + `<name>_atlas.json` too; reports sit under `result[<format>]` with `stability`): `pixi` → `<name>_pixi.json` (PixiJS v8 Spritesheet; per-frame `anchor` = feet pivot, which Pixi applies as each texture's `defaultAnchor`; per-animation `fps` / `loop` under `meta.mode8.animations`; load with `Assets.load("<name>_pixi.json")`), `phaser` → `<name>_phaser_atlas.json` (the atlas plus a per-frame feet `anchor` that Phaser applies as the frame's custom pivot / sprite origin) + `<name>_phaser_anims.json` (keys `<name>_<animation>`, `frameRate`, `repeat` `-1` loop / `0` one-shot; load with `this.load.atlas("<name>", "<name>_atlas.png", "<name>_phaser_atlas.json")` + `this.load.animation(key, "<name>_phaser_anims.json")` — the texture key must be the export name), `love2d` → `<name>.lua` (returns `{image, width, height, fps, pivot, order, frames, animations}`), `css` → `<name>.css` + `<name>_demo.html` (classes `.m8-<name>`, `.m8-<name>--<frame>`, `.m8-<name>--anim-<animation>`), `indexed` → `<name>_indexed.png` (mode `P`, index 0 transparent, palette order = `--palette`) + `<name>.hex` (fails on semi-transparent or off-palette pixels), `unity` (experimental) → `<name>_atlas.png.meta` (Sprite Multiple, point filter, Y-flipped rects, bottom-left custom pivots; `--pixels-per-unit` 1–4096, default 16; `--guid-namespace` seeds the GUIDs). Stable: everything except `unity`. Every output `--name` / `--prefix` must be 1–128 of `[A-Za-z0-9_.-]`, starting alphanumeric, without `..`; bad names, options, or palettes fail with `InputError` before anything is written. The PixiJS and Phaser outputs are verified against pinned engine builds in headless Chromium (`MODE8_CONFORMANCE=1`, `tests/conformance/`).

`mode8 ui --out-dir DIR` (`--kinds all` or `dialog_box,panel,button,slot_frame,health_bar`; `--style bevel|flat|rounded|scifi`; `--palette`; `--materials body=stone,accent=gold,bar=foliage` (names from `mode8 list materials`); `--font builtin|none|PATH.fnt`; `--name ui`; `--formats png,json,godot`; `--size WxH`; `--sheet`; `--godot-res-prefix`) writes `<name>_<piece>.png` (button → `button_normal|hover|pressed|disabled`, health_bar → `health_bar_frame|fill`), `<name>_ui.json` (per-piece size, 9-slice `margins`, `content` insets, `min_size`), `<name>_<piece>_stylebox.tres` (stretched, nearest-filtered), `<name>_button_focus_stylebox.tres`, `<name>_health_bar.tscn`, `<name>_font.png` / `.fnt` (the theme's font, a white tint mask), and `<name>_theme.tres` (Godot `Theme` for `Panel`, `PanelContainer`, `PopupPanel`, `AcceptDialog`, `Button`, `ProgressBar`, plus `DialogBox` / `SlotFrame` type variations of `PanelContainer`). `--source PNG --margins L,T,R,B` (with `--kinds <piece>`) re-exports a hand-edited piece; `--size` / `--style` are rejected with `--source`.

`mode8 font --out-dir DIR` (`--name font` = BMFont face, `--color`, `--outline`, `--shadow` as `#rrggbb`, `--scale 1..16`, `--mono`, `--formats png,fnt,json`) writes the built-in 5×9 font (7 px caps, 2 px descenders, proportional unless `--mono`; 95 ASCII glyphs; report `size` = the Godot font size that draws it 1:1) as AngelCode BMFont text `<name>.fnt` + `<name>.png` + `<name>_font.json`; Godot 4, PixiJS (`Assets.load`), and LÖVE (`love.graphics.newFont`) load the `.fnt` directly.

`mode8 init DIR --template T` starters are all CPU-deterministic. Each asset is journaled as `create_asset` and lint-clean against the template palette, which is copied to `palettes/`.

| Template | Palette, UI style, tiles | Assets |
| :--- | :--- | :--- |
| `platformer` | `nes_master_gothic`, `bevel`, 32×32 side view | `hero` (64×72 knight + frames), `slime`, `ground`, `wall`, `window`, `pillar`, `ledge`, `stairs`, `door`, `torch`, `chest`, `crate`, `coin`, `potion` |
| `topdown` | `snes_16bit_overworld`, `rounded`, 32×32 | `hero` (48×48 + frames), `slime`, `grass`, `dirt`, `water`, `tree`, `signpost`, `chest`, `heart`, `coin`, `gem` |
| `isometric` | `isometric_terracotta`, `flat`, 40×20 | `hero`, `house`, `tower`, `floor`, `lawn`, `tree`, `chest`, `coin`, `potion` |
| `scifi` | `cyberpunk_neon`, `scifi`, 32×32 side view | `mech` + frames, `blob`, `starfighter`, `hull`, `wall`, `ledge`, `stairs`, `pillar`, `door`, `crate`, `energy_cell` |

What else a starter writes:
- `ui_dialog_box`, `ui_panel`, `ui_button`, `ui_slot_frame`, `ui_health_bar` assets (sidecar `ui: {kind, style, state, margins, content, min_size}`).
- A runnable Godot 4 project in `godot/`: `project.godot`, `main.tscn`, `player.gd`, and the exported sprites, TileSet, UI kit, theme and font under `godot/art/`.
- `README.md` and `preview.png` (the scene at 2x, identical to Godot's render).

Characters keep their pose as `draft.png` for `mode8 gen --draft`. The report adds `godot {dir, main_scene, files, viewport, tile_size, view}`, `preview` and `readme`. Existing assets are reported under `skipped` unless `--force`. Follow the report's `next` commands, which are relative to the project root.

`mode8 maps <png-or-dir>... --out-dir DIR` writes per-sprite `<stem>_n.png` (pixel-quantized normal map; Godot / OpenGL Y-up convention) and `<stem>_e.png` (emission mask) with the same `--parts`, `--bevel` (default `auto`), `--relief`, `--strength`, `--levels`, `--emissive*` flags, plus `--name` (a single sprite → exactly `<name>_n.png` / `<name>_e.png`; several → `<name>_<stem>_n.png` / `_e.png`).

`--emissive` (on `export` and `maps`) picks what glows: presets `auto` (default; bright saturated accents, foliage-safe), `neon` (cool neon / magic hues), `flame` (warm fire, embers, gold), `none` (alone only), exact `#rrggbb` colors, or a union such as `neon,#ffcc00`. Tune presets with `--emissive-min-chroma` (OKLab, default 0.13) and `--emissive-min-lightness` (0–1, default 0.58), and keep colors dark with `--emissive-exclude '#rrggbb,...'`. Glowing regions smaller than 4 px are dropped. Reports include `emissive_coverage`; an `emission_coverage_high` warning (>25% of opaque pixels) usually means the preset is catching skin, foliage, or UI — tighten the thresholds or exclude those colors. MCP: `emissive`, `emissive_min_chroma`, `emissive_min_lightness`, `emissive_exclude` on `mode8_export` / `mode8_maps`.

`mode8 lint` / `mode8 verify` quality flags: `--quality` (advisory `orphan_pixels`, `jaggies`, `ramp_harmony` warnings with pixel coordinates; pass result unchanged; `ramp_harmony` groups colors by the palette's declared `#ramp`s), `--quality-strict` (warnings exit `1`), `--quality-rules a,b` (subset; implies `--quality`). MCP: `quality`, `quality_rules` on `mode8_lint` / `mode8_verify`. `mode8 lint --art-type T` (MCP `art_type`) adds the measured quality-bar rules, which do fail the lint; `--draft` reports `pose_match`, and `--min-pose-match` (MCP `min_pose_match`) gates it.

`mode8 layers <list|add|set|delete|reorder|merge-down|flatten> --project-root DIR --asset NAME` (max 32 layers; each op is one undoable journal entry; `master.png` is re-flattened every time): `add [--image-path PNG] [--name] [--layer-id ID] [--opacity 0-255] [--visible | --hidden] [--position top|bottom|above:ID|below:ID]` (a flat asset becomes a stack first), `set --layer-id ID [--image-path PNG] [--name] [--opacity] [--visible | --hidden] [--expected-layer-sha256]`, `delete --layer-id ID` (never the last), `reorder --order a,b,c` (all ids, bottom → top), `merge-down --layer-id ID`, `flatten` (drop the stack, keep the master). All take `--expected-sha256` and `--actor human|agent|cli`; edit reports carry `action` (`add`, `set`, `delete`, `reorder`, `merge_down`, `flatten` — the `mode8_project_edit_layers` vocabulary) and `layers list` reports `master_sha256`. `mode8 aseprite export --project-root DIR --asset NAME --layered --out FILE` writes the stack as real Aseprite layers (visibility, opacity, blend mode).

MCP tools (`mode8 mcp`, 28): pipeline `mode8_draft` (`source`, `colors`, `key_color` for a draft from a concept image), `mode8_gen` (`prompt_mode`, `min_pose_match`, `backend_wait`; no `palette` = auto palette), `mode8_anim`, `mode8_tile` (`variant`, `variants`), `mode8_export`, `mode8_lint` (`art_type`, `min_pose_match`, `dither_ok`), `mode8_pixelize`, `mode8_doctor`, `mode8_verify` (`render_scene`, `render_golden`), `mode8_check_animation`, `mode8_recolor` (`shader=true` + `variants` `name=palette,...` / `{name: palette}` + `godot_res_prefix` also writes the Godot palette-swap shader, like `mode8 recolor --shader`), `mode8_fx`, `mode8_import`, `mode8_maps`, `mode8_ui`, `mode8_font`; `mode8_export` `formats` also takes `pixi`, `phaser`, `love2d`, `css`, `indexed`, `unity`, with `palette` (indexed color table), `pixels_per_unit` and `guid_namespace` (unity); `mode8_ui` (`out_dir`, `kinds` string or list, `style`, `palette`, `materials`, `font`, `name`, `formats`, `size`, or `source` + `margins` to re-export a hand-edited piece — `size` / `style` must then be omitted, `sheet`, `godot_res_prefix`); `mode8_font` (`out_dir`, `name`, `color`, `outline`, `shadow`, `scale`, `mono`, `formats`); starter `mode8_project_init` (`project_root`, `template` `platformer|topdown|isometric|scifi`, `name`, `force`; returns `assets`, `skipped`, `godot`, `preview`, `next`); project co-editing `mode8_project_info`, `mode8_project_get_asset`, `mode8_project_create_asset`, `mode8_project_save_master`, `mode8_project_save_override`, `mode8_project_history`, `mode8_project_undo`, `mode8_project_redo` (journaled `agent` edits, `expected_sha256` conflict detection, shared undo/redo with the Studio; responses with `can_undo` also carry `next_undo_op` / `next_redo_op` / `undo_deletes_asset`); layers `mode8_project_layers` (stack bottom → top with per-layer `sha256`, `null` for a flat asset, plus master and per-layer previews), `mode8_project_save_layer` (`image_path`; omit `layer_id` to add one at `position` `top|bottom|above:<id>|below:<id>`, or pass `layer_id=<id>` to replace its pixels; optional `name`, `visible`, `opacity`, `expected_sha256`, `expected_layer_sha256`, `respect_pins`), `mode8_project_edit_layers` (`action` `init|set|reorder|delete|duplicate|merge_down|flatten`, with `layer_id`, `name`, `visible`, `opacity`, `order`, `expected_sha256`). `mode8_project_save_master` takes `on_layers` `error` (default: layered assets are refused with `LayeredAssetError`, `error.layered` / `error.layer_count`) or `flatten` (replace the master and drop the stack in one undoable entry).

Mode 8 Studio (`mode8 studio`) artist tools a human collaborator may use on the same project: Marquee Select & transform (`Q`: move, nudge, copy / cut / paste, flip, one undo step per commit), 3×3 Tiled Canvas (`T`: wrap painting, `Offset ½`, 1px wrap-shifts; automatic for `tile` assets), Pixel-Perfect 1px strokes (`Perfect`), ramp-aware Shade brush (`U`, right-drag lightens), Color Replace (palette `Replace`: secondary → primary), a Generate tab (`Create` / `Repaint region`, an Art type selector, `Advanced`: style reference, colors, background, color matching, dither, tiling; live job progress, streamed candidates, `Use this`), Candidate Compare (pin, wipe divider, hold `\` to see the art under it), a four-way backdrop cycle (`K`: checker, night sky, charcoal, light), a Live Palette Editor (the Palette panel's edit button: recolor, reorder, add or remove colors, `Save` to `palettes/<name>.gpl` — bundled palettes fork to `<name>_custom` — or `Save and apply` to remap the open asset), a Ramp Builder (`Add ramp`: a 4-step hue-shifted shading ramp around any color), `.gpl` / `.hex` palette `Import` (button or drag-and-drop; pure black is dropped), a non-destructive Live Swap `Preview` of any palette on the canvas before `Swap`, a Layers panel (eye toggle, double-click rename, opacity, add / duplicate / delete / up / down / merge / flatten, with a confirmation before flattening), an atomic `Offset ½` that shifts master, layers, pins, and parts as one undo step, a Checks tab (Ready / Needs attention, pose-match meters, a `Craft checks` toggle), an emission preset selector, opt-in Export checkboxes for `Aseprite` (plus `<name>_layers.aseprite` for layered assets), `Godot Scene`, `Normal Map`, and `Emission Map`, engine-format groups (Godot; Web: PixiJS, Phaser, CSS; Other: LÖVE, Indexed PNG, Unity — experimental) with an indexed-palette picker and a pixels-per-unit field (text exports such as `.lua`, `.css`, `_demo.html`, `.meta`, `.hex`, `.fnt` download as plain-text attachments), and a `UI Kit` option in the New Asset dialog (kind + style; the asset sidecar records `ui: {kind, style, state, margins, ...}`). Layer edits a human makes in the Studio show up in `mode8_project_layers` and the shared journal. Palettes saved or imported in the Studio are ordinary project palettes in `palettes/<name>.gpl`: Studio, MCP project tools and `mode8 import --palette` find them by name, but other CLI `--palette` flags take a bundled palette name or a file path, so pass `--palette palettes/<name>.gpl`.

Art types (default size · preset · auto-palette colors): `sprite` (64×72 · kleinedit · 16), `topdown` (48×48 · kleinedit · 16), `portrait` (96×96 · style · 32), `isometric` (96×96 · style · 24), `scene` (240×135 · style · 48), `icon` (32×32 · style · 16); `tile` (64×64 · style, wraps X+Y) is experimental — use `mode8 tile` / `mode8 autotile` for terrain. Presets: `kleinedit` (FLUX.2 Klein 4B, repaints a `--draft`) and `style` (Z-Image-Turbo, text-to-image).

Available archetypes (`mode8 list archetypes`; shaded blockouts, e.g. knight 64×72, wolf 80×56, boss 144×144; `--size` draws any size, including 1.0's): `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `adventurer_right`, `adventurer_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `slime`, `shrine`, `topdown_hero`, `portrait_bust`, `isometric_block`, `isometric_tower`, `mech_right`, `mech_left`, `starfighter`.
Available rigs (`mode8 anim --rig`): `humanoid`, `quadruped`, `boss_quadruped`, `flyer`, `topdown`, `mech`, `vehicle`.
Available tile kinds (`mode8 list tiles`, 37): terrain `grass`, `dirt`, `water`, `cobble`, `scifi_panel`, `iso_tile` (drawn natively at `--size`; `--variants N` writes mutually seamless variants); side view `ground_top`, `ground_fill`, `wall_back`, `ledge`, `pillar`, `stair_step`, `window_arch`, `door`; structures and props `brick`, `platform`, `stair_up`, `stair_down`, `gate`, `sconce`, `torch`, `signpost`, `crate`, `chest`, `tree`; items `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `coin`, `energy_cell`; UI `hud_portrait`. Autotile edges use the terrain's darkest color (`--outline-color black` for #000000); `--view side` for platformer ground; TileSets carry a physics layer (`--no-physics` to drop it).
Bundled palettes (pass by short name or path; `mode8 list palettes`; each declares named `#ramp` material ramps, `mode8 list materials`; `mode8/palettes/` is MIT):
- 16-bit SNES: `snes_16bit_overworld` (32) · Cozy Pastel: `cozy_pastel_rpg` (24) · Cyberpunk Neon: `cyberpunk_neon` (24) · Game Boy DMG: `gameboy_dmg` (4)
- 1-Bit Monochrome: `monochrome_1bit` (2) · Vibrant 16: `vibrant_16` (16) · Cutscene Painterly 48: `cutscene_painterly_48` (48) · Isometric Terracotta: `isometric_terracotta` (24)
- Classic NES Gothic: `nes_crimson_hero`, `nes_cobalt_brick`, `nes_ember_beast`, `nes_bone_knight`, `nes_flame_prop`, `nes_gilded_boss`, `nes_master_gothic`, `nes_midnight_bg`
