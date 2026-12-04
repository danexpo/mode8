# Changelog

All notable changes to Mode 8 are documented in this file.

Entries are grouped by release, newest first, under **Breaking changes**, **Added**, **Changed**, **Fixed**, **Security**, and **Known issues** headings. Versions follow [semantic versioning](https://semver.org/); from 1.0.0 the public contract is [`docs/CONTRACT.md`](https://github.com/danexpo/mode8/blob/main/docs/CONTRACT.md).

## [Unreleased]

## [1.2.0] - 2026-12-03

Zero-friction onboarding across CLI, coding agents, and Studio.

### Added

- **Bundled agent skill + `mode8 skill` CLI:** `SKILL.md` and its `skill/*.md` reference guides now ship inside the wheel (`mode8/data/`), so `uv tool install` / `pip install` users no longer need to clone the repo. Run `mode8 skill --install claude|codex|cursor|opencode|pi|project` (`--global` for user-wide agent folders), `mode8 skill --mcp-config all` for copy-pasteable MCP client configs, or `mode8 skill --print`.
- **Zero-config `mode8 setup`:** `--comfy-dir` is now optional — `mode8 setup` auto-detects a local ComfyUI install from a running local ComfyUI (`/internal/folder_paths`), `MODE8_COMFY_DIR` / `COMFY_DIR`, or standard OS locations (`~/Documents/ComfyUI` for ComfyUI Desktop on Windows/macOS, `~/ComfyUI` on Linux).
- **Studio first-run welcome, starter packs & drag-and-drop import:**
  - `POST /api/project/starter` lets users scaffold any built-in starter game (`platformer`, `topdown`, `isometric`, `scifi`) straight from Studio's empty state.
  - `POST /api/assets/import` powers 1-click file picking and drag-and-drop import of `.png` and layered `.aseprite` files anywhere onto the Studio stage.
  - Studio's Generate tab now renders copyable `mode8 setup` command rows whenever ComfyUI is reachable but missing preset models.

### Fixed

- **Windows-safe `mode8 doctor` setup commands:** `_shell_quote` now emits PowerShell/CMD-safe double-quoted paths on Windows instead of POSIX single quotes.

## [1.1.1] - 2026-12-03

Python 3.11 compatibility hotfix, full CI matrix stabilization, and onboarding doc sync.

### Fixed

- **Python 3.11 syntax compatibility:** replaced a Python 3.12+ nested-quote f-string in `mode8/starters.py` so Python 3.11 installs and runs cleanly as advertised.
- **CI & conformance tests:** made `TestOutputsGolden` `doctor` output deterministic regardless of whether Godot is on `PATH`, updated stale subcommand/tool/BMFont glyph counts (`29` commands, `33` MCP tools, `191` glyphs), built `site/manual` ahead of site-consistency checks in CI, and validated starter GDScript templates inside real generated Godot starter projects.
- **Docs & quickstart clarity:** synced CLI/MCP/palette counts in `README.md` and `docs/manual/agents/mcp.md`, made the default continuous skeleton `mode8 anim` rig the primary README example (with `--parts` optional for custom masks), and added `uv tool upgrade mode8` instructions to `docs/manual/start/install.md`.

## [1.1.0] - 2026-12-03

Post-1.0 ergonomics, deterministic scene compositors, and animation/Studio fixes driven by the 6-model benchmark and community testing.

### Added

- **Deterministic CPU scene compositors (`mode8 compose`):**
  - `mode8 compose vn` (MCP: `mode8_compose_vn`) layers a backdrop, character bust/sprite, optional 9-slice text frame, nameplate, and crisp pixel text onto a target palette canvas with automatic palette locking and binary alpha.
  - `mode8 compose iso` (MCP: `mode8_compose_iso`) builds dimetric isometric tactical/board scenes from a JSON spec (`tiles`, `units`, `props`, `highlights`, `hud`) with automatic depth sorting, tile elevation, and palette-locked output.
- **Positional kinds on `mode8 ui` and `mode8 fx`:** both commands now accept positional `KINDS` arguments in addition to `--kinds` (passing both raises a clean usage error).

### Changed

- **Standalone `value_structure` lint calibration:** standalone sprites with 35%–55% near-black coverage (dark cloaks, Gothic armor, shadowed silhouettes) and secondary 2-step accent groups (<35% share alongside a dominant 3+-step ramp) now emit warnings instead of hard-failing `mode8 lint --quality`.
- **Transparent-prompt scenery guardrails:** `mode8 gen` now warns when `--bg transparent` prompts include scenery/backdrop terms and adds clean negative/reinforcement guidance in `prompt_mode="auto"`.

### Fixed

- **Inter-part joint cracks in `mode8 anim --parts` and band/custom rigs:** adjacent parts moving 1–2 px apart (such as `quadruped` `run_0` shifting `torso` against legs, `boss_quadruped` `cast`, `humanoid` walks, and custom JSON rigs) no longer open transparent slits that the auto-outliner turned into solid horizontal black bars. Seam sealing uses bounding master pixels only (preserving palette lock, mirror symmetry, open leg gaps, and `idle` pockets).
- **Master outline color preserved in `--parts`:** `render_parts_rig` now detects and preserves non-black dark outlines (`own_outline_color`) instead of injecting `#000000`.
- **Studio toolbar icon centering:** scoped `.icon` block sizing to `svg.icon` so `.btn.icon` / `<summary class="btn icon">` and `.seg button` icons stay vertically and horizontally centered.

## [1.0.0] - 2026-12-01

First stable release: unified v1 contract (`mode8 schema`, [`docs/CONTRACT.md`](https://github.com/danexpo/mode8/blob/main/docs/CONTRACT.md)) plus the full quality push. Every procedural generator is redrawn from named material ramps; `gen` turns each render into pixel art on its own pixel grid (two passes by default with a draft) and gates it with measured quality rules; built-in rigs articulate real limbs with contact-pose walks and per-frame timing; Godot exports work in any project as they are; the starter templates are runnable Godot games with curated generated actors; the CLI prints a human summary on a terminal; Studio is redesigned; and the error envelope, exit codes, and one-name-per-concept contract are frozen under Semantic Versioning. Every breaking change against 0.9.0 and the initial 1.0 contract freeze is numbered below (**BC1** to **BC43**).

### Breaking changes

**Upgrading from 1.0 in one minute**

- Scripts that parse the output: piped output is still the JSON envelope. On a terminal you now get a human summary, so add `--json` (or set `MODE8_FORMAT=json`) where a script reads a terminal. `--format json` is now a usage error: use `--json` (BC14).
- `lint --min-iou` is now `--min-pose-match`. `gen --strength` and `--preset zctrl` are gone, so use `kleinedit` (BC6, BC8).
- `gen --bg corners` is now `--bg transparent`, `--bg opaque` is `--bg keep`; `pixelize --bg corners` is `--bg transparent` (BC25).
- `gen --art-type tile` is gone: terrain comes from `mode8 tile` and `mode8 autotile` (BC26).
- Animation frame names changed: the humanoid walk is `walk_0`..`walk_5`, idle is `idle`..`idle_3`, the attack is `windup`, `attack`, `recover`; `breath`, `bob` and `hover` are `idle_1` (BC28).
- Props and UI kits are outlined in the palette's darkest color, not `#000000`: pass `tile --outline-black` or `ui --outline-black` for the old look (BC29, BC42).
- Godot files now reference their PNGs by relative paths. Pass `--godot-res-prefix res://assets` to keep 1.0's absolute paths (BC13).
- `artkit/palettes/<name>.gpl` is now just the bundled name `<name>`. The `artkit/drafts` PNGs are gone: run `mode8 draft <archetype>` instead (BC12).
- Default sizes doubled (`gen`, `draft`, `mode8 init`). Pass `--size` for 1.0's sizes, for example `mode8 draft knight_right --size 32x36` (BC3).
- Starter asset names changed (`brick` is now `wall`, `block` is now `house`, and `cobble` is gone; see BC15 and BC41). The UI kit and font moved under `godot/art/` (BC15).

**Generation (`gen`, `pixelize`, `lint`)**

- **BC1** `gen`: `--dither` defaults to `none` for every art type (portrait and scene were `bayer4`). A requested dither is applied only on smooth gradients.
- **BC2** `gen`: each render is resampled on its own detected pixel grid. It is reduced to `--size` only when the art is finer, preserving lines and never upsampling. The style preset's render size is matched to `--size` (the `--res` / `res` default is now auto). The background is keyed by its measured color, including enclosed gaps such as between the legs, and baked ground shadows and frames are removed. New report keys: `native_size`, `block`, `reduction`, `grid_fit`, `grid_reliable`, `palette_fit`, `fidelity`, `pose_match`, `outline`, `outline_added`, `prompt_mode`, `bg_color`. Candidates gain `failed_rules`, `fidelity`, `pose_match`, `native_size`, `block`, `reduction`.
- **BC3** Default canvases grow:
  - `gen`: sprite 64x72 (was 32x36), topdown 48x48 (32x32), portrait and isometric 96x96 (64x64), icon 32x32 (24x24), scene 240x135 (320x180).
  - Draft archetypes double (knight 64x72, wolf 80x56, boss 144x144). `--size` still draws an archetype's 1.0 size natively.
  - `mode8 init` writes `default_size = [64, 72]`, which is also the fallback when `mode8.toml` has none.
  - `gen` warns when it reduces more than 2:1.
- **BC4** `gen`: with no `--palette` and no `--colors`, `gen` now builds an auto OKLab palette sized for the art type instead of failing (CLI, MCP, Studio). Sizes: sprite, topdown and icon 16 colors; isometric 24; portrait 32; scene 48. With `--palette`, color clusters are mapped onto it (`--colors` sets the cluster count) and `palette_fit` is reported. The default `--metric` is `oklab`.
- **BC5** `gen`: a draft-guided prompt is wrapped in a blockout-repaint instruction. `--prompt-mode raw` / `prompt_mode: "raw"` sends the prompt as written. Style prompts forbid frames and name the key background. Prompts should describe the subject only.
- **BC6** `gen` / `lint`: the draft silhouette match becomes the advisory `pose_match`.
  - `lint --min-iou` is now `--min-pose-match` (MCP `min_iou` is now `min_pose_match`) and has no default gate. `gen` gains `--min-pose-match` too.
  - Measured quality-bar rules decide pass/fail and ranking: `grid`, `fidelity`, `palette_fit`, `orphan_ratio`, `dither`, `color_budget`, `key_residue`, `frame_border`, `double_outline`, `subject_fill`, `ground_shadow`, plus `tile_seam` and `tile_lattice` for tiles. `lint` applies them with `--art-type` (MCP `art_type`) and takes `--dither-ok`.
  - Review sheets name the failing rule instead of printing FAIL.
- **BC7** `gen`: an outline is added only where the art has none, in its darkest color. `--outline-black` draws it in #000000, and `--no-outline-black` never adds one. Without an art type, no surface adds an outline (MCP `mode8_gen` and Studio jobs used to force a black one).
- **BC8** The `zctrl` preset is removed from gen, inpaint, doctor, setup, MCP and Studio, and `gen --strength` goes with it. `doctor` and `setup` no longer check for or download the ControlNet model.
- **BC9** `gen`: candidates render and save one at a time.
  - If ComfyUI stops answering, finished candidates are kept with a warning. Each candidate is retried once if the backend answers again within `--backend-wait` seconds (default 30; MCP `backend_wait`).
  - With nothing finished, the run fails with `BackendError` (exit 3), carrying `hint`, `start_command` and `log_path`.
  - Stop / Ctrl-C deletes the prompt in flight.
  - `kleinedit` without `--draft` is refused before ComfyUI is contacted (`error.param: "draft"`).
- **BC21** `mode8 pixelize` / `mode8_pixelize` run the grid-aware pipeline that `gen` uses (`pixelize_render`).
  - `--size` defaults to the detected art-pixel grid.
  - Colors cluster in OKLab: `--colors` defaults to 16, clusters map onto `--palette` when it is given, and `--metric` defaults to `oklab`.
  - A transparent source keeps its transparency.
  - The report's `block` is a number, and the report gains `native_size`, `reduction`, `grid_fit` and `palette_fit`.

**Procedural art and palettes (`draft`, `tile`, `autotile`, `ui`, `font`)**

- **BC10** `draft`: all 20 archetypes are redrawn as shaded blockouts (material ramps, light from the top left, neutral default colors), so output pixels change. New: `draft --source IMAGE --size WxH [--colors N] [--key-color #rrggbb]` turns a concept render into a draft. On MCP, `mode8_draft` takes `source`, `colors` and `key_color`, and `archetype` is optional with `source`.
- **BC11** `tile` / `autotile`: every terrain and prop is redrawn from named ramps.
  - Terrain is drawn natively at its size, with mutually seamless variants (`tile --variant N --variants N`, MCP `variant` / `variants`).
  - 8 new side-view kinds: `ground_top`, `ground_fill`, `wall_back`, `ledge`, `pillar`, `stair_step`, `window_arch`, `door`.
  - Autotile edges use the terrain's darkest color, not #000000 (`--outline-color black` restores black). New autotile flags: `--style`, `--view`, `--size`, `--variant`, `--interior-variants`, `--no-physics`, `--occluders`.
  - The autotile manifest is `format_version` 2 and stores the palette name.
- **BC12** Bundled palettes live only in `mode8/palettes/` (MIT, `mode8/palettes/LICENSE`) and declare `#ramp` material ramps. `nes_master_gothic` is revised. `artkit/`, with its palettes and 1x pose drafts, is removed. `mode8 list materials` lists the ramp names.
- **BC18** The bitmap font is redrawn on a 5x9 grid with descenders. It is proportional by default (`font --mono`, MCP `mono`) and has tight outline metrics. Reports gain `size`, the Godot font size that draws it 1:1.
- **BC19** UI kits are drawn from the palette's named material ramps (`ui --materials body=stone,accent=gold`, MCP `materials`), with no single-pixel ornaments. `ui --font builtin|none|PATH` (MCP `font`) picks the theme font.

**Godot, export and verify**

- **BC13** Godot exports reference their PNGs relative to each `.tres` / `.tscn` by default. `--godot-res-prefix` (export, autotile, ui, recolor; MCP `godot_res_prefix`) defaults to unset/`relative`, and a `res://...` value keeps absolute paths. Other Godot output changes:
  - Textures are wrapped in nearest-filtered CanvasTextures, so they render crisp in any project.
  - `.tscn` scenes autoplay idle, with the body fitted to the feet (`export --scene-kind`, optional `mode8_actor.gd`, `--no-actor-script`).
  - TileSets get a physics layer.
  - UI StyleBoxes are STRETCH. The Theme includes the pixel font, a focus ring and a health-bar scene.
  - The palette-swap shader is exact under any filter and honors `modulate`.
  - An existing non-TileSet `.tres` is never overwritten (`AssetExistsError`).
- **BC17** `export --formats gif` writes one GIF per animation (`<name>_<anim>.gif`). `<name>.gif` is the idle loop (or the first animation's). `--gif-transparent` keeps transparency.
- **BC20** `verify --check-anim` / `mode8_check_animation`:
  - Foot-drift and bbox-jitter limits scale with the frame height by default: 2/4 px at 36 px, 4/8 px at 72 px. Explicit values are unchanged, and the report gains `limits_scaled`.
  - Center drift is measured on the pixel mass (each frame row gains `mass_cx`).
  - Pose animations (`attack`, `fire`, `cast`, `hurt`, ...) skip the width check.
  - The shared feet pivot of every export is measured on the idle frame first. This fixes `anim --master` frames standing 1 px below the pivot line.
  - `verify` treats a BMFont page as a font (no `stray` rule) and a one-color page as a tint mask (`tint_masks`).
- **BC23** Lighting maps (export `normal` / `emission`, `mode8 maps`):
  - `--bevel` defaults to `auto`, sized from the sprite (was 2.5 px).
  - New `--relief` (default 2.0) adds interior relief from the art's own shading. On MCP, `bevel` accepts `"auto"`, plus a new `relief` parameter.
  - Emission maps drop glowing regions smaller than 4 px, and the `flame` preset includes the flame's core.
  - With `normal`, export also writes `<name>_lit_frames.tres`.

**Recolor**

- **BC22** `recolor` without `--source-palette` (and `--shader` without a source palette) keeps the light-to-dark order across all colors. Every sprite color is mapped by its global lightness position to the closest hue among destination colors within 0.08 OKLab L (`recolor.VALUE_WINDOW`), so a lighter color never lands darker. Before, 1.0 paired ramps by size rank, which could put a light gold on a dark green. An explicit `--source-palette` keeps ramp-to-ramp pairing.

**CLI**

- **BC14** CLI output: a human summary on a terminal, the JSON envelope when piped.
  - `--json` / `--human` replace `--format`. They work anywhere on the line and are mutually exclusive; `MODE8_FORMAT` still works.
  - Inside a project, `--palette`, gen `--size` and `--project-root` default to `mode8.toml`.
  - Bare `mode8` prints grouped help.
  - New `mode8 list`.
  - A retired flag (`--format`, `lint --min-iou`, `gen --strength`) is a usage error that names its replacement.

**Starter projects**

- **BC15** Starter templates (`mode8 init --template`, `mode8_project_init`) are rebuilt from the new art, one palette each. Each starter is a runnable Godot 4 project:
  - It contains `godot/` with `project.godot`, `main.tscn` (the hero on collidable terrain, with props and a HUD) and `player.gd`, a copy of the new MIT `starter_player_side.gd` / `starter_player_top.gd` template that extends the exported `mode8_actor.gd`.
  - It also has `README.md` and `preview.png` (the scene at 2x, identical to Godot's render).

  Asset names changed:
  - platformer: `hero slime ground wall window pillar ledge stairs door torch chest crate coin potion`
  - topdown: `hero slime grass dirt water tree signpost chest heart coin gem`
  - isometric (40x20 tiles): `hero house tower floor lawn tree chest coin potion`
  - scifi: `mech blob starfighter hull wall ledge stairs pillar door crate energy_cell`

  1.0's `brick`, `platform`, `block`, `iso_tile`, `cobble` and `scifi_panel` assets are gone, and `stairs` is now the `stair_step` kind. The UI kit and font moved from `exports/ui` and `exports/font` to `godot/art/ui` and `godot/art/font`, and the theme uses the starter's outlined palette font. Report changes:
  - New keys: `godot {dir, written, main_scene, files, viewport, tile_size, view}`, `preview`, `readme`, `palette_variants`, `outputs.readme` and `outputs.preview`.
  - `next` holds short commands relative to the project root, with no absolute paths and no `--palette`.
  - `init --list-templates` entries gain `title`, `view`, `tile_size` and `viewport`.

**Studio**

- **BC16** Studio is redesigned: a tool rail, docks, an options bar, a collapsible timeline, a status bar and a checker backdrop. The mouse wheel pans and Ctrl+wheel zooms.
  - The inspector tabs are Generate / Checks / Export / History, and the lint badge reads Ready / Needs attention / Empty.
  - Undo never deletes an asset by accident (`keep_asset`).
  - Jobs report stage, step, elapsed time and ETA, stream candidates, and fail with a plain title and hint. New `POST /api/jobs/{id}/retry`. Gen jobs take `prompt_mode` and `min_pose_match`.
  - Every response that has `can_undo` (Studio, MCP project tools, `mode8 layers list`) also carries `next_undo_op`, `next_redo_op`, `undo_deletes_asset`, `next_undo_label` and `next_redo_label`.

**Generation, animation & procedural art (round 2: BC24–BC43)**

- **BC24** `gen`: a draft-guided run (`kleinedit` with `--draft`) now renders two passes per candidate: the first repaint is reduced to the target size, then handed back to the model on that pixel grid to clean it up (`--passes 1|2`, MCP / Studio `passes`; default 2 with a draft, else 1). About 30% slower, and output pixels change. `--res` for a draft preset is now the first-pass canvas (default 512, 768 or 1024 by draft size) instead of being ignored; drafts are uploaded on a square canvas with an 8% key margin. Reports gain `passes`, `passes_requested`, `pass1 {native_size, block, reduction}`, `sharpness`, `models_freed`, `backend_restarted`; candidates gain `passes`, `pass1`, `sharpness`. `inpaint` and `cast` take `--passes` too (default 2).
- **BC25** `gen --bg` / MCP `bg` take `transparent` (key the backdrop to alpha), `fill` (key it, then fill with the palette's darkest dark neutral) or `keep` (the backdrop as drawn). `corners`, `opaque` and `none` are refused with a usage error naming the new value. Portraits default to `fill` and always come out at exactly the requested canvas; scenes default to `keep`. `pixelize --bg corners` / `bg="corners"` is now `transparent`. Reports gain `bg_fill` and `requested_size`.
- **BC26** `gen --art-type tile` (MCP `art_type: "tile"`, Studio art type `tile`) is removed: a diffusion model cannot draw a terrain tile that survives repetition. It is a usage error that points at `mode8 tile <kind>` and `mode8 autotile <kind>`. `lint --art-type tile` stays for procedural tiles.
- **BC27** `gen` / `lint --art-type`: four new gating rules decide pass/fail and ranking: `detail_loss` (reduced more than 2.5:1 without the second pass), `sharpness` (edges lost against the render), `value_structure` (a major color group with fewer than 3 value steps, or a darkest color covering more than 35% of the subject), `bg_shape` (a flat backdrop shape kept behind the subject); `key_residue` now counts key-hued blended pixels anywhere, not only in enclosed gaps. Candidates that passed before can fail. Scenes are never resampled by a fractional factor: within 25% of `--size` they keep their own grid and size (`size` differs from `requested_size`, with a warning), further off they are reduced 2:1 or 3:1. The advisory `lint --quality` rule `orphan_pixels` warns at the gate's limits (isolated pixels over 10% of the sprite, or noise specks inside a flat region or floating in transparency over 0.5%; new metric `flat_orphan_ratio`) instead of 1.5%, so the highlights and eye glints of refined art are no longer reported as noise.
- **BC28** Built-in rigs pose real limb parts (head and torso stay pixel-identical; `blob` squashes and stretches) and their frame sets change: humanoid `idle idle_1 idle_2 idle_3` (4 fps, held 2,1,2,1), `walk_0`..`walk_5` (10 fps), `jump`, `windup attack recover` (8 fps, held 2,1,2), `hurt`; quadruped `run_0`..`run_5` (12 fps); boss `charge_0`..`charge_5`; every skeleton rig gains a 4-frame idle and `hurt`; `breath` (boss, topdown, mech), `bob` (flyer) and `hover` (vehicle) are now `idle_1` (old frames still fold into `idle` on import). New built-in rig `blob` (idle, walk, hop, attack, hurt); the `slime` archetype animates with it (also in `cast`). Animations carry an optional `durations` list (ticks of the fps a frame is held), stored only when some frame is held longer. `anim` reports `method`, `archetype`, `fit {iou, mode}`. New: `draft --pose NAME` (MCP `pose`), `anim --archetype ARCH` (MCP `archetype`), `list archetypes` lists each archetype's poses.
- **BC29** Props get a 1px contour in the palette's darkest non-black color (was `#000000`); `tile --outline-black` (MCP `outline_black`) restores black. Reports and metadata gain `outline`, `outline_color`.
- **BC30** Terrain and props are redrawn: terrain features sit on a 4x4-tile macro layout so variants differ in placement; terrain variants are weighted calm / light / feature (about 60/25/15; reports `weights`, `classes`; TileSets and `.tsx` write them as probabilities); `autotile` of an organic terrain now carries 8 weighted interior variants by default (was 2 for blob47, 1 for blob16) and per-terrain edges (`--style` gains `grass`, `dirt`, `water` with a 2-frame foam line, `curb`); stairs, ledges, torches and sconces are redrawn with treads, brackets and backplates. Output pixels and sheet sizes change.
- **BC31** `fx`: the 8 standalone effects are redrawn as shape-first effects of 8 frames by default (was 6; sprite effects keep 6), outlined in the effect's darkest ramp tone (`--outline black` / MCP `outline: "black"` restores `#000000`, `none` drops it), with per-frame durations; every run also writes `<prefix or fx>.anim.json` so `export` keeps the timing. `--frame-count` defaults to the effect's own count.
- **BC32** `ui`: kits are redrawn with label colors that reach 4.5:1 on their surface; the flat style's border is a light rule; bevel corner studs are opt-in (`--studs`); the full kit adds `checkbox` (and radio), `slider`, `tab`, `tooltip` and `cursor`, so `--kinds all` writes more files (icon pieces as `<name>_<piece>_texture.tres`, a `<name>_preview.tscn`); the manifest is `format_version` 3 with `text_colors` and `studs`.
- **BC33** `font`: exports 191 glyphs (ASCII plus Latin-1) and a kerning table (`kernings` in the `.fnt`, `kernings` in the JSON v3) by default; kerned text is up to 2 px narrower per pair; `Y` is redrawn. `--charset ascii` and `--no-kern` (MCP `charset`, `kern`) give 1.0's 95 unkerned glyphs.
- **BC34** `recolor`: colors are grouped into material families (tinted greys apart from saturated hues) and paired with the destination's ramps by neutrality and hue first (a neutral family takes the palette's metal / neutral / stone ramp), then mapped by value: strictly ordered within a material, a darker color of another material at most 0.2 L above a lighter one. Steel stays steel on every bundled palette. Supersedes BC22; output pixels change.
- **BC35** Lighting maps, emission `auto`: only light sources glow (bright, not the lit highlight of a larger same-material surface, not a body lit from the top left, and glowing into darker tones of its own hue, standing at the silhouette, a cool hue or neon-saturated). Cloth, skin, roofs, slimes, gold trim and gems no longer glow; torches, sconces, FX, lamps and neon do. `neon` / `flame` are unchanged.
- **BC36** `godot_scene`: the CharacterBody2D shape is the torso column kept within the feet span (a wide stance or a quadruped gets a body under the torso, not one foot); `recover` frames never carry a hitbox (like `windup`), and the hitbox clip times follow the frames' ticks.
- **BC37** Every exporter honors per-frame `durations` (ticks): atlas JSON `duration`, Godot SpriteFrames, GIFs, Phaser, Pixi, LÖVE, CSS, Unity and Aseprite. LÖVE exports also write the `mode8_sprite.lua` runtime (MIT); Unity exports also write an AnimationClip per animation and an AnimatorController (with `.meta` files; still experimental).
- **BC38** `mode8 export ASSET` inside a project exports that asset (frames, recorded timing, edited `boxes.json`) into `godot/art/ASSET` (a Godot starter) or `exports/ASSET`; `--out-dir` is therefore optional in the parser (still required for frame inputs, as an error naming `--out-dir`) and `--name` / `--formats` default to the asset's. `export --palette` now defaults to the project palette inside a project, as its help said. `mode8 anim assets/<name>/master.png` names frames `<name>_<frame>.png` (was `master_<frame>.png`), so `export --name <name>` gets plain animation names. `aseprite export` of an asset folder (`assets/<name>`) or `--project-root --asset` writes the asset's frames with their timing (was draft + master, or the master alone); `aseprite export` of a frame folder reads the `mode8 anim` timing sidecar; `aseprite import` / `import` of an `.aseprite` rebuild fps and per-frame ticks from the frame durations (was the mean rate).
- **BC39** `verify --check-anim` / `mode8_check_animation`: frames of a deforming rig (`blob`, read from the frames' timing sidecar or the asset's `master.m8.json`) skip the bbox size checks (feet and center are still checked; report `rig`, `deforming`); a starter UI piece's state frames (`ui_states`) are not checked as an animation.
- **BC40** `cast`: a manifest without `outline_black` follows `gen`'s outline policy (an outline only where the art has none, in its darkest color); `true` still forces `#000000` (was: forced black by default).
- **BC41** Starters rebuilt: curated generated heroes and enemies (MIT, `mode8/starter_art`), animated with the round-2 rigs (`blob` for slimes); stairs, corbel shelves, transition terrain (grass over dirt/water), tree variants, contact shadows, isometric grass/paving and pitched-roof house, and the sci-fi kit (no stone or wood); redrawn UI kit and kerned font; torches and wall lights flicker with a palette-locked light pool; an enemy patrol (`enemy.gd`, MIT). Asset names per template changed: topdown's `tree` is now `oak`/`pine`/`birch`/`sapling`; isometric drops `tower`/`floor`/`lawn` for `house`/`grass`/`paving` (pickup uses `gem`); scifi drops `starfighter`/`ledge`/`pillar` for `deck`/`vent`/`pipe`/`catwalk`/`wall_light`. `next` exports with `mode8 export <asset>`.
- **BC42** `ui`: UI kit outer outlines follow the palette's darkest color (like props and generated art; the flat style keeps its own frame-ink contour). `mode8 ui --outline-black`, MCP `mode8_ui.outline_black`, and Python `outline_black=True` restore `#000000`. Reports and `<name>_ui.json` manifests gain `outline_black`.
- **BC43** Walk contact poses and `stride_px`: the 6-frame walk (`humanoid`, `mech`, `topdown`) has contact poses on frames 0 and 3 (both feet down) and a longer stride. Legged walk/run/charge timing records `stride_px` (planted-foot travel per cycle, in master pixels), which flows through `mode8 anim` / `<prefix>.anim.json`, `mode8 export`, `mode8 import`, Studio asset JSON, and starter actor movement speeds.

### Added

**CLI, errors and setup**

- `mode8 list [palettes|archetypes|tiles|rigs|templates|art-types|fx|materials]` prints the names a flag accepts; palettes show swatches on a terminal. `mode8 help <command>` works, every command's help has an example, and `mode8 schema` lists them as `commands.<cmd>.examples` with a `description`.
- Errors carry `suggestions` (close matches for a mistyped value) and a `hint` on every surface. A backend error also carries `start_command` and `log_path`.
- An unwritable output path is an `InputError` (exit 2, `param`), and an `--out-dir` that names a file is refused before anything runs. Ctrl-C prints a `KeyboardInterrupt` envelope and exits 130.
- `gen`, `inpaint` and `cast` show progress on a terminal: the candidate and sampler step being rendered.
- `mode8 doctor` reports `environment` (Mode 8 and Python versions, platform, installed extras, Godot), `preset_art_types`, `comfy_dir`, `missing_models[].size_bytes` and the exact `setup_commands` to run.
- `mode8 setup` shows download progress and sizes, reports free disk space, and resumes partial downloads. It fails on a truncated download instead of keeping it, and honors `HF_ENDPOINT` (a Hugging Face mirror).
- `mode8.errors.AssetExistsError` (also exported from `mode8`) is raised when creating or importing an asset whose name is already taken:
  - It is an `InputError` (CLI exit 2, MCP `error.type: "AssetExistsError"`, Studio 409) with extras `asset` and `path`, the project-relative asset directory.
  - It is also a Python `FileExistsError`, so existing `except FileExistsError` handlers keep working.
  - `mode8 schema` lists it under the error types and the error extras.
- `--comfy-url` on `mode8 gen`, `mode8 inpaint` and `mode8 cast`, `comfy_url` on the `mode8_gen` MCP tool, and `comfy_url` keyword arguments on `generate_asset`, `inpaint_region` and `generate_cast`.
- `mode8 schema` error extras now list Studio's unknown-field `InputError` extra `fields` and the MCP-only `LayeredAssetError` extra `hint`.

**Godot and export**

- `mode8 verify --godot-project DIR --render-scene res://main.tscn [--render-golden PNG] [--render-frame N] [--render-max-diff N]` renders a scene headless with Godot, saves the frame and optionally compares it with a golden image. The result is under the report key `godot_render`.
- `export --scene-kind auto|character|static|sprite` picks the `godot_scene` root, and character scenes get a small `mode8_actor.gd` controller (skip it with `--no-actor-script`).
- The UI kit writes `<name>_button_focus_stylebox.tres` and a themed `<name>_health_bar.tscn`.
- `mode8 anim` writes a timing sidecar, `<out_dir>/<prefix>.anim.json` (result key `timing_sidecar`), recording each animation's frames, fps and loop. `mode8 export` and `mode8 import` read it for those PNGs, so per-animation fps survives: an `attack` at 10 fps no longer comes back at 8. `export --animations` also accepts the sidecar, and `mode8 anim --parts` writes it too.
- `mode8 verify --check-anim` reports each frame's `anchor` (`grounded` / `airborne`) and the checks it skipped in `skipped_checks`. Frames dropped by `--exclude` are listed in `excluded`.
- `mode8_recolor` takes `shader`, `variants` (`"name=palette,..."` or `{name: palette}`) and `godot_res_prefix`, mirroring `mode8 recolor --shader --variants --godot-res-prefix`. It can now write the Godot palette-swap shader, lookup texture and material that the README promised.

**PC-98 cutscenes, visual novels and website (`mode8.dev`)**

- Bundled 16-color NEC PC-9801 noir palette (`pc98_16.gpl`), `pc98` (256×160, 16-color ordered Bayer4 dither) and `vn_bust` (128×160, transparent bottom-anchored half-body character bust) art types in `gen` and `lint`, and the double-bordered `pc98` style in `mode8 ui`.
- Bottom-anchored background measurement (`measure_background(..., exclude_bottom=True)`) so half-body `vn_bust` sprites whose torso spans the bottom border chroma-key cleanly without green fringe.
- Live genre showcases (PC-98 noir visual-novel cutscene and stepped-elevation FF Tactics battlefield), custom domain `mode8.dev` (`site/CNAME`), one-line GitHub install instructions, and the unedited 6-model agent benchmark (`site/models.html`).
- Studio `POST /api/assets/{name}/export` accepts `formats` as a comma-separated string, as well as a list (like `--formats` and the MCP tool).
- The autotile JSON gains `format_version` and `mode8_version`, like the UI-kit and font manifests (`app` / `version` are kept).

**Art and Python API**

- `mode8.__all__` gains `pixelize_render` (the grid-aware core of `gen` and `pixelize`), `make_draft_from_image`, and `ramp(palette, material, n=None)` / `palette_ramps(palette)`, which read a palette's `#ramp` metadata.
- In the modules: `mode8.pixelize.detect_grid`; `mode8.drafts.draft_from_image`, `ARCHETYPE_INFO`, `DRAFT_SIZES` and `LEGACY_SIZES` (1.0's sizes); and `mode8.gen.BackendError`, a documented error type (exit 3).
- `mode8.godot_paths` (how exported `.tres` / `.tscn` files reference their PNGs: relative or under a `res://` prefix) and `mode8.godot_project` (writes Godot projects and TileSets, runs headless Godot scripts).
- `mode8 pixelize --no-despill` and `mode8_pixelize` `despill` (on by default, as in `gen`); the pixelize report gains `despill`.

**Packaging**

- The wheel and sdist ship `mode8/starter_art/**` (MIT) and `mode8/templates/love2d/**` (MIT), each with its own `LICENSE` file.
- The sdist ships the user manual (`docs/manual`: pages, section index, screenshots and its reference generator), `skill/*.md` (on-demand agent references paired with `SKILL.md`), and the Godot test harness (`tests/godot`). The 4 MB generation-quality calibration renders (`tests/quality`) stay out of it.

**Round 2 additions (non-breaking)**

- `mode8 icons ITEM... --out-dir DIR` (MCP `mode8_icons`) draws a matching set of up to 16 inventory icons.
- `MODE8_COMFY_START` / `mode8.toml comfy_start` opt in to restarting a dead ComfyUI once per run (`doctor` reports `comfy_start` and `comfy_start_source`); ComfyUI models of the other family are freed before a switch.
- 23 new `tile` kinds (isometric ground and props, left stairs and ledge caps, a sci-fi kit, bush, rock, flower, tree variants), `tile --shadow` (contact-shadow decal `<out>_shadow.png`), and two-terrain transitions `autotile grass_dirt|grass_water|dirt_water`.
- New `fx` kinds `dust_puff`, `heal`, `pickup`; `ui --preview PNG [--preview-scale N]` renders a mock screen with measured label centring and contrast.
- `export --extrude N --power-of-two --box-overrides boxes.json` (MCP `extrude`, `power_of_two`, `box_overrides`); `init --refresh-godot [--assets a,b]` (MCP `mode8_project_init refresh_godot`).
- MCP expands to 31 tools (`mode8_inpaint`, `mode8_autotile`, `mode8_icons`); unknown MCP arguments and mistyped enum values carry `suggestions`; undo/redo answers carry `undo_restores_asset` and `switch_to`, and a duplicated asset counts as a creation for `undo_deletes_asset`.
- Every CLI command takes `-q` / `--quiet`; `mode8 list formats`; `mode8 studio` prints a human ready block on a terminal; Studio gains asset rename/duplicate/delete/restore, canvas resize, frame operations with ticks, gameplay-box editing, export `extrude` / `power_of_two`, export folder / zip / open, and AI animation jobs (58 HTTP routes).

### Changed

- `lint --quality` `ramp_harmony` groups the colors a sprite uses by the palette's declared `#ramp`s, so colors from two materials are no longer graded as one "muddy" ramp.
- With the `mcp` extra installed, `mode8 --version` and the other commands start about 3x faster: the MCP SDK is imported only when it is used.
- `README.md` is rewritten as a concise front door (< 9 KB) linking into the user manual; `SKILL.md` is split into a concise core (< 7 KB) plus on-demand `skill/*.md` references.

### Fixed

- Creating an asset whose name was taken (`Mode8Project.create_asset`, `mode8_project_create_asset`, Studio `POST /api/assets`) raised a bare `FileExistsError`, which meant exit 3 and an undocumented error type. It now raises `AssetExistsError` (exit 2, Studio 409).
- The ComfyUI URL is resolved the same way everywhere: `--comfy-url` / `comfy_url`, then the `COMFY_URL` environment variable, then `comfy_url` in the project's `mode8.toml`, then `http://127.0.0.1:8188`.
  - `gen`, `inpaint`, `cast` and `doctor` ignored `mode8.toml` (only Studio read it). They now use the nearest `mode8.toml` at or above the current directory.
  - Studio generation jobs route their requests to the Studio's URL per worker thread instead of rewriting the process-wide `COMFY_URL`.
- `mode8 layers list` silently ignored `--expected-sha256` and `--actor` (flags it shares with the editing subcommands). It now refuses them with an `InputError` (exit 2) whose `param` names the flag.
- An unrecognized argument after a subcommand (`mode8 lint x.png --bogus`) reported the top-level `mode8` usage in `error.usage` and on stderr. It now reports that subcommand's usage, like every other subcommand usage error.
- `docs/CONTRACT.md` documented `Mode8Project(project_root)`, but the constructor's parameter is `root`. The contract renderer now prints the real signature.
- Studio export errors for `formats` carry `error.param: "formats"`.
- The missing-extra hints (`mode8 studio`, `mode8 mcp`) also show the source-checkout form, `pip install -e ".[studio]"` / `pip install -e ".[mcp]"`.
- `mode8 draft` / `mode8_draft` help said "side-profile", although the archetypes also include top-down, portrait, isometric and sci-fi drafts.

**Animation, verify, export and engines**

- `mode8 verify` passed while checking nothing. `--assets-dir` now walks subfolders, as `lint` does. A run with no sprite, or `--check-anim` with no folder of 2+ frames, is an `InputError` (exit 2, `error.param`) whose message says how to point at the right folder, for example `--include-root` for frames that sit loose in `--assets-dir`.
- `verify --check-anim` compared every frame with `idle`, so animations that leave the ground on purpose failed foot drift. Each animation now uses its own anchor rule: grounded animations are compared with the `idle` feet, and airborne ones (`jump`, `fall`, `hurt`, `hit`, `knockback`) are checked for horizontal drift only.
- `mode8 anim --frames idle` rendered only the single `idle` frame and dropped `breath` on the `topdown`, `mech` and `boss_quadruped` rigs. An animation name now selects the whole animation; frame names keep working.
- The atlas JSON `meta.frameTags` left out animations whose frames were not contiguous (`attack` = `windup` + `attack`). Exported frames are now packed animation by animation, so every animation gets a tag in every engine format. The order of the frames in export reports changes accordingly.
- The Godot scene's body `CollisionShape2D` stopped 1 px short of the feet (11 px with a part map). It now reaches the lowest opaque row of `idle`.
- `mode8 export missing.png` is a `NotFoundError` with `error.path`, as documented.
- `error.param` is now set on the `InputError`s of `export` and its MCP tool: `--fps 0`, unknown `--formats`, indexed off-palette colors, `facing`, `guid_namespace`.
- `error.param` is likewise set on the `InputError`s of `anim` and its MCP tool: unknown `--frames` and rig errors. A rig error names the rig argument of each surface (`rig` / `rig_file`; Studio: `rig`).

**Art and color**

- `mode8 aseprite export --color-depth 8 --palette <bundled>` mapped the black outline onto the palette's darkest color. Black is now kept in the index map, as in the indexed engine format.
- `mode8 recolor --shader`'s lookup texture now uses the same mapping as the recolored PNGs.
- `mode8 pixelize` kept key-tinted edge pixels. It now despills the keyed silhouette edge with the same defaults as `gen` (including a `bg corners` background), and so does `gen`'s corner-key fallback.
- `lint --quality --palette`: `ramp_harmony` graded the whole palette instead of the colors the sprite uses, so every sprite got the same warnings and pristine starter art failed. It now grades only the colors present.
- Starter art failed its own `lint --check-interior-black`. The generators now close interior black pixels (`mode8.lint.close_interior_black`).
- Importing onto an existing asset name (`mode8 import`, `mode8_import`, `import_to_project`) raised `FileExistsError` (exit 3). It now raises `AssetExistsError` (exit 2).
- `error.param` is set on about 190 more `InputError`s (for example `font --color red`). A bad `--target-palette` / `--source-palette` (and `recolor --variants`) names that parameter instead of `palette`.
- A layered Aseprite export named its frame `frame_0`, which re-imported as `frame_00`. It is now `frame_00`, so the round trip keeps the name.
- `import --layers keep` treated layer ids that differ only in case as distinct. Layer ids are now unique case-insensitively.
- `mode8 import` of a PNG folder now reads the `mode8 anim` timing sidecar next to the frames. Frames the sidecar does not cover are still grouped by name.
- `mode8 anim --parts` reported `rig: null` for a `--rig-file` parts rig. It now reports the rig's name.

### Known issues

- Studio's candidate tray can show a streamed candidate twice while a job is still running.
- CLI `mode8 recolor --name` names only the shader files, while the MCP tool's and Python API's `name` also suffixes the recolored PNGs.
- Studio / MCP `create_asset` and `anim` frames can still leave interior black pixels from `add_outer_outline`.

### Contract freeze (unified surface against 0.9.0)

Mode 8 1.0 unifies the result envelope, the error shapes and the names of every concept across the CLI, MCP, Studio HTTP and the Python API, documents and golden-tests that surface (`mode8 schema`, [`docs/CONTRACT.md`](https://github.com/danexpo/mode8/blob/main/docs/CONTRACT.md)), and freezes it under Semantic Versioning: from here on minor releases only add, and anything removed is deprecated for at least one minor release first.

#### Breaking changes (0.9.0 -> 1.0.0 contract freeze)

Everything below is a change against 0.9.0. Old names are removed, not aliased.

**Envelope and errors (all surfaces)**

- Every JSON result carries `"ok": true | false`: CLI success documents gain `"ok": true` (check commands keep `pass`); every Studio JSON object response carries `"ok": true`.
- Every error is `{"ok": false, "error": {"type", "msg", ...extras}}` on CLI stdout, in MCP results and in Studio HTTP bodies. Studio errors were `{"ok": false, "error": "<msg>", ...}` with top-level extras: `conflict`, `layered`, `path`, `layer_count`, `used_by`, `can_undo` / `can_redo` now live inside `error`.
- Conflict extras: Studio `expected_hash` / `actual_hash` -> `error.expected_sha256` / `error.actual_sha256` (+ `error.path`, `error.conflict: true`); MCP conflict errors gain `error.conflict: true`. Python `ConflictError.expected_hash` / `.actual_hash` -> `.expected_sha256` / `.actual_sha256`.
- Studio layered refusal: top-level `layered`, `layer_count` -> `error.layered: true`, `error.asset`, `error.layer_count`.
- The key `error` is reserved for the envelope; a failure reported inside a success document is `failure: null | {type, msg}`: doctor `error: "<str>"` -> `failure` (CLI, `mode8_doctor`, `GET /api/doctor`); `mode8 setup` `files[].status: "error"` + `error` -> `status: "failed"` + `failure`; gen `failed_candidates[].error` (and the progress event's `failed.error`) -> `failure`; Studio job objects (REST and WS `job_progress` / `job_error` / `job_complete`) `error: "<Type>: <msg>"` -> `failure: {type, msg}`.
- Every command that can exit 1 reports a top-level `pass`: doctor (CLI had none, MCP had `ready`) -> `pass` on every surface, `ready` removed; gen / inpaint `lint_pass` (top level and per candidate) -> `pass`; cast `all_lint_pass`, `members[].lint_pass` and the member event's `lint_pass` -> `pass`, and a dry run reports `pass: true`; `mode8 ui` / `generate_ui` / `mode8_ui` and `mode8 init --template` / `scaffold_project` / `mode8_project_init` add a top-level `pass` next to the nested `lint.pass`; `mode8 setup` reports its download result as `pass` (was `ok`).
- New exception classes in `mode8.errors` (all exported from `mode8`): `InputError` (a `ValueError`), its subclasses `NotFoundError`, `NothingToUndoError`, `NothingToRedoError`; `ConflictError`, `LayeredAssetError` and `ProjectVersionError` moved there (still importable from `mode8.project`).
- Error messages and string extras longer than 1000 characters are clipped (`... (N chars, truncated)`); values echoed inside messages are clipped to 200 characters.

**Exit codes and error types**

- An invalid user-supplied value (format, palette, name, size, margins, color, scale, `pixels_per_unit`, emissive token, template, kind / style, fps, conflicting options) exits **2** with `error.type: "InputError"` (was exit 3, `ValueError`); the `mode8 init` config conflict is an `InputError` with `path` / `conflicts` extras (was `ConfigConflictError`, exit 3). MCP input errors report `InputError` (was `ValueError`).
- Something the caller named that does not exist -- a missing input file or directory, project root or `mode8.toml`, asset, layer id, asset without a layer stack, job, palette, export file -- is `NotFoundError` everywhere: CLI exit 2 (several paths were `FileNotFoundError`, exit 3), Studio 404, extras `path` or `asset` / `layer_id` / `job_id` / `palette`. An unknown palette name (`--palette` and friends) is an `InputError` listing the bundled palettes (was `FileNotFoundError`: CLI exit 3, Studio 404 -> 400).
- Nothing to undo / redo: MCP and Python `LookupError`, Studio 400 `error: "<msg>"` -> `NothingToUndoError` / `NothingToRedoError` everywhere (extras `asset`, `can_undo`, `can_redo`; CLI / MCP input error, Studio 400).
- A malformed JSON input file (`recolor --color-map`, `export --animations`, MCP `color_map` string): `JSONDecodeError` exit 3 -> `InputError` exit 2 with `error.path`.
- An unreadable image input (`UnidentifiedImageError`, `DecompressionBombError`): exit 3 / Studio 500 -> `InputError` exit 2 / Studio 400.
- An output file of the wrong kind (`tile --out t.txt`, `draft --out <dir>`, any fixed-format `--out` / `--sheet` / `--overlay`): `ValueError` exit 3 -> `InputError` exit 2.
- Output names and prefixes follow one rule, `mode8.errors.validate_output_name` (1-128 of `[A-Za-z0-9_.-]`, alphanumeric first, no `..`), with `InputError` on every surface. Before, the rules differed per module (`autotile --name a/b` was a `FileNotFoundError` exit 3, `recolor --name a/b` was silently ignored without `--shader`, font names allowed at most 64 characters, export names allowed spaces).
- An explicitly empty format selection (`--formats ""`, Studio `formats: []`, `export_sprites(formats=[])`, `export_autotile(formats=[])`) is an `InputError` (it silently meant the default).
- MCP: wrong-typed or out-of-range arguments are checked against each tool's `input_schema` and reported as `InputError` with `error.param` (were `ValueError` / `TypeError` / `AttributeError` from inside the tool); an unknown argument is an `InputError` (was a `TypeError`); an unknown tool is `UnknownToolError` (was `UnknownTool`).
- Studio status codes: `ProjectVersionError` 400 -> 409; a plain `ValueError` / `TypeError` that is not an input error 400 -> 500 (`error.type` = the exception class); a symlinked or escaping palette / asset file request stays 400 as `InputError`; palette still in use: `error.type: "PaletteInUseError"` with `error.used_by` (409); auth / host rejections are `AuthError` (401) / `ForbiddenError` (403); an unknown route is `NotFoundError` (404); a wrong method is 405 `MethodNotAllowedError` (was `text/plain`); an unhandled exception is a 500 envelope without traceback (was a `text/plain` traceback); an invalid UTF-8, over-4300-digit-integer or deeply nested JSON body is 400 `InputError` (was 500); a body with a non-JSON `Content-Type` is 415 `UnsupportedMediaTypeError` (was parsed anyway).
- Studio request bodies are capped: 2 MiB, 96 MiB for the pixel PUT, layer add and inpaint job routes; larger bodies are 413 `PayloadTooLargeError` with `limit` (were parsed without a cap).
- Studio mutating routes refuse unknown or removed body fields (`expected_hash`, `above`, `format`, `gpl`, ...) with 400 `InputError` and `fields` (they were silently ignored -- `expected_hash` on pixel / master / outline writes meant no conflict check at all).
- `mode8 studio` binds its socket before printing the ready document: a busy port is only the error envelope (exit 3; the ready document used to be printed first); `--port` outside 1..65535 is an `InputError` (exit 2).

**CLI**

- `export`, `ui`, `font`, `autotile`: `--format` -> `--formats`.
- `export --unity-guid-namespace` -> `--guid-namespace` (MCP / Studio `guid_namespace`).
- `ui --from PNG` -> `--source PNG`.
- `recolor --from PALETTE` / `--to PALETTE` / `--map FILE` -> `--source-palette` / `--target-palette` / `--color-map`.
- `import`, `layers *`, `aseprite export`: `--project DIR` -> `--project-root DIR`.
- `tile --src`, `fx --src` -> `--source`; the positional `src` of `pixelize`, `import`, `aseprite import` is named `source` (help / schema only).
- `fx --frames N` -> `--frame-count N` (`anim --frames` keeps its name: a list of frame names).
- `aseprite export --layers` (bool) -> `--layered` (`import --layers keep|flatten` keeps its name); `aseprite export --depth` -> `--color-depth`.
- `layers remove` / `order` / `merge` -> `layers delete` / `reorder` / `merge-down`; `layers set` / `delete` / `merge-down --layer ID` -> `--layer-id ID`.
- `layers add`: `--image PNG` -> `--image-path PNG`, `--id ID` -> `--layer-id ID`, `--above ID` / `--below ID` -> `--position top|bottom|above:<id>|below:<id>`, `--hidden` (dest `hidden`) -> `--visible` / `--hidden` (dest `visible`, as `layers set`); `layers set --image` -> `--image-path`.
- `verify --project-dir DIR` -> `--godot-project DIR`; `verify --anim-include-root` -> `--include-root`.
- `gen --key COLOR` -> `--key-color COLOR`; the `gen --outline` alias is removed (use `--outline-black`); `gen --no-outline` -> `--no-outline-black`.
- `init --palette` / `--size` -> `--default-palette` / `--default-size`.
- New caps (see *Added*: limits): sizes, scales, padding, fps and counts over a documented limit are an `InputError` (e.g. `export --fps` above 60, which used to be accepted).

**MCP**

- `mode8_recolor`: `from_palette` / `to_palette` -> `source_palette` / `target_palette` (report keys renamed alike).
- `mode8_verify`: `project_dir` -> `godot_project`.
- `mode8_tile`, `mode8_fx`, `mode8_pixelize`, `mode8_import`: `src` -> `source`; `mode8_fx`: `frames` -> `frame_count`.
- `mode8_project_save_layer`, `mode8_project_edit_layers`: `layer` -> `layer_id`; `mode8_project_edit_layers` also echoes `layer_id` for set / delete / duplicate / merge_down.
- `mode8_doctor`: `ready` removed; `pass` (as on the CLI and Studio).
- Resources: `mode8://palettes` returns `{"ok": true, "palettes": [...]}` (was a bare list, now the Studio `GET /api/palettes` shape); `mode8://archetypes` returns `{"ok": true, ...}`.
- `mode8 schema`'s `mcp` section, when the specs are unavailable, reports `failure: {type, msg}` (was `error: "<str>"`).

**Studio HTTP**

- `POST /api/assets/{name}/layers/order` -> `POST /api/assets/{name}/layers/reorder`.
- `POST /api/assets/{name}/layers`: `above` / `below` -> `position` (`top`, `bottom`, `above:<id>`, `below:<id>`; `index` kept).
- `POST /api/jobs/{id}/accept`: only `index` (the `candidate_index` alias is gone). `POST /api/jobs/gen` / `inpaint`: only `asset` (the `name` fallback is gone). `POST /api/jobs/inpaint` mask: `mask_b64` (raw RGBA or L), `mask_png_b64` or `mask_rect` (`mask_rgba_b64`, `rgba_b64`, `mask_l_b64` removed).
- `POST /api/palettes/import`: `text` only (`gpl` removed). `DELETE /api/palettes/{name}`: `force` only as a boolean body field (`?force=1` removed). `DELETE .../layers/{layer_id}`: `expected_sha256` / `actor` only in the body (no query parameters).
- `GET /api/info`: `project` (the mode8.toml config) -> `config`; `version` -> `mode8_version` (also in the WS `hello` event). `GET /source`: `{license, version, source_url}` -> `{ok: true, license, mode8_version, source_url}`. `mode8 studio` ready document: `{studio, url, ..., version}` -> `{ok: true, url, ..., mode8_version}` (the `studio` duplicate of `url` removed).
- `GET /api/palettes`: a bare list -> `{"ok": true, "palettes": [...]}`.
- Layer mutation responses carry `action` (`add`, `set`, `delete`, `reorder`, `duplicate`, `merge_down`, `flatten`; delete also `layer_id`). `GET .../layers`: `{ok, layers, master_sha256}` -> `{ok, asset, layered, layer_count, layers, master_sha256, can_undo, can_redo}` (= `mode8 layers list` = `mode8_project_layers`).
- `GET .../history`: `{ok, history: [{id, ts, actor, op, asset, target_file, before_sha256, after_sha256, meta}]}`, default limit 50 -> `{ok, asset, count, entries: [{id, ts, actor, op, target_file, before_sha256, after_sha256, files, sidecar_keys, meta}], can_undo, can_redo}` (the `mode8_project_history` shape), default limit 20, 1..500.
- `POST .../undo` / `redo`: `{ok, undo|redo: {...}, asset: <details>, lint, sha256, stale, can_undo, can_redo}` -> the MCP shape `{ok, action, asset, entry_id, undoes|redoes, op, actor, sha256, drift, exists, summary, lint, can_undo, can_redo}`.
- `POST .../export`: `{ok, out_dir, formats, files: {key: path}, urls, frame_count, report: {frames, animations, godot_atlas_res_path, godot_scene, maps, engines: {<fmt>}, aseprite, aseprite_layers}}` -> the `export_sprites` report itself (project-relative paths; `atlas`, `godot.atlas_res_path`, `godot_scene`, `maps`, each `<fmt>` at the top level, `frames`, `animations`, ...) plus `aseprite` / `aseprite_layers`, `files: [paths]` (a list, as on the CLI), `paths: {key: path}` (the old role-keyed `files` map) and `urls: {key: url}`. Role keys: `pixi_json` -> `pixi_spritesheet_json`, `phaser_json` -> `phaser_anims_json`, `phaser_atlas` -> `phaser_atlas_json`, `css_css` / `css_html` -> `css_stylesheet` / `css_demo_html`, `love2d_lua` -> `love2d_module_lua` (`indexed_png`, `indexed_hex`, `unity_meta`, `atlas_png`, `atlas_json` unchanged).
- Studio export `fps: 0` / `gif_scale: 0` are a 400 `InputError` (they silently meant the default).

**Python API** (`mode8.__all__`)

- `export_sprites`: `input_paths_or_dir` -> `inputs`, `parts_path` -> `parts`, `min_chroma` / `min_lightness` / `exclude` -> `emissive_min_chroma` / `emissive_min_lightness` / `emissive_exclude`; `generate_lighting_maps` likewise (`parts`, `emissive_*`).
- `generate_fx`: `palette_path` -> `palette`, `sheet_path` -> `sheet`, `src` -> `source`, `frames` -> `frame_count` (report keys `src` / `frames_per_kind` -> `source` / `frame_count`).
- `generate_ui`: `palette_path` -> `palette`, `sheet_path` -> `sheet`. `generate_tile_image`: `palette_path` -> `palette`, `src_image` -> `source`.
- `import_to_project`: `src` -> `source`, `asset_name` -> `name`, `palette_name` -> `palette`, `skip_empty=True` -> `keep_empty=False` (inverted, as CLI `--keep-empty` / MCP `keep_empty`).
- `recolor_sprites`: `from_palette` / `to_palette` -> `source_palette` / `target_palette`. `animate_image`: `frames_filter` -> `frames`. `write_aseprite`: the private `_tags` keyword is no longer in the public signature.
- `init_project` / `scaffold_project`: `root` -> `project_root`.
- `lint_image`: `draft_image` -> `draft`. `pixelize_image`: `key=((r, g, b), tol)` -> `key_color=(r, g, b)`, `key_tol=55`.
- `palette` on `generate_tile_image`, `lint_image`, `pixelize_image`, `check_quality`, `generate_fx`, `generate_ui`, `export_sprites` takes a bundled palette name, a palette file path or a color list / array (some took only a path and raised `FileNotFoundError` for a name, `pixelize_image` only an array).
- `Mode8Project.undo` / `redo` / `history` / `can_undo` / `can_redo`: `asset` -> `name`; `Mode8Project.save_master`: `im` -> `image`.

**Report keys**

- `project` -> `project_root`: `mode8 init`, `scaffold_project` / `mode8 init --template` / `mode8_project_init`, `mode8 aseprite export --project-root`.
- Engine reports: pixi `json` -> `spritesheet_json`; phaser `json` -> `anims_json`, and `atlas_json` now names the new `<name>_phaser_atlas.json` (the duplicate of the shared atlas path is gone; the shared atlas stays under `atlas.json`); css `css` / `html` -> `stylesheet` / `demo_html`; love2d `lua` -> `module_lua` (`indexed` `png` / `hex` and `unity` `meta` unchanged). Every engine report has `files: [...]` plus those role keys.
- `mode8 ui` (generate): `png: {piece: path}` + `pieces: {piece: {metadata}}` -> `pieces: {piece: path}` + `piece_meta: {piece: {metadata}}` (`png` removed, `source: null`); `mode8 ui --source`: `source: "<path>"` + `png: {path, copied}` -> `source: {path, copied}` (`png` removed).
- maps and export `maps`: `min_chroma` / `min_lightness` / `exclude` -> `emissive_min_chroma` / `emissive_min_lightness` / `emissive_exclude`.
- `mode8 layers list`: `{asset, layers, sha256}` -> `{asset, layered, layer_count, layers, master_sha256, can_undo, can_redo}`; `mode8 layers` edit `action`: `remove` / `order` / `merge` -> `delete` / `reorder` / `merge_down`.
- `mode8 lint --quality`: `quality.strict` (CLI only) removed (`--quality-strict` only changes the exit code).
- verify warnings say `godot_project` (was `project_dir`).

**Manifests and files**

- `<name>_font.json`: `version` (the format) -> `format_version` (int) + `mode8_version` (str); the duplicate `atlas_w` / `atlas_h` removed (`atlas_size` stays).
- `<name>_ui.json`: `app: "mode8"` + `version: "<app version>"` -> `format: "mode8-ui-kit"`, `format_version: 1`, `mode8_version`.
- The Godot 4 GDScript templates moved from `templates/godot4/` to `mode8/templates/godot4/` (they now ship inside the wheel).

### Added

- **`mode8 schema [--section cli|mcp|exit_codes|formats|project|http|limits]`** (the 26th subcommand): one deterministic JSON document describing every CLI command and flag (introspected from argparse), every MCP tool's input schema and the resources (read without the optional `mcp` SDK), the exit codes, every format with its stability (`unity` and the quality `score` experimental), the project format (`PROJECT_FORMAT_VERSION`, `mode8.toml` keys, `SIDECAR_SCHEMA` and sidecar keys, layer stack), the Studio routes with their accepted body fields and body caps, and the limits.
- **`docs/CONTRACT.md`**, the stability contract rendered from `mode8 schema` by `python -m mode8.contract --write docs/CONTRACT.md` (`--check PATH` for CI): what is frozen, what is experimental, the deprecation policy, and the golden review process.
- **Golden contract tests**: `tests/golden/schema_v1.json` (the whole schema) and `tests/golden/outputs_v1.json` (recursive key sets and value types of every offline CLI report, representative MCP results and every Studio route response), regenerated deliberately with `MODE8_REGEN_GOLDEN=1`; `tests/test_contract_doc.py` fails when `docs/CONTRACT.md` is stale.
- **Documented limits** (`mode8/limits.py`, `mode8 schema --section limits`): canvas side 1024 (drafts, tiles, `gen` / `pixelize` targets, `init --default-size`, new assets, UI pieces), Studio image side 4096, FX side 512 and 64 frames, 256 frames per export / import, 4096 sheet cells, atlas side 8192, padding 64, scale 16 (`--gif-scale`, `font --scale`), GIF frame side 4096, fps 60, 16 candidates (`--n`), render resolution 4096, 32 layers, Studio body caps. A value over a limit is an `InputError` naming the parameter (`error.param`).
- **Stable Python API**: `mode8.__all__` (`pixelize_image`, `lint_image`, `check_quality`, `animate_image`, `generate_tile_image`, `generate_fx`, `export_sprites`, `generate_lighting_maps`, `recolor_sprites`, `generate_ui`, `export_font`, `scaffold_project`, `import_to_project`, `read_aseprite`, `write_aseprite`, `Mode8Project`, `init_project`, the exception classes, `__version__`), resolved lazily (PEP 562) so `import mode8` never loads NumPy, Pillow or the optional extras until used, plus a `py.typed` marker. New `Mode8Project.asset_summary`, `history_report`, `compact_entry`.
- `mode8.exitcodes` (`OK`, `CHECK_FAILED`, `USAGE`, `RUNTIME`); `mode8.errors` (`InputError`, `NotFoundError`, `NothingToUndoError`, `NothingToRedoError`, `error_payload`, `validate_output_name`, ...).
- CLI usage errors also print `{"ok": false, "error": {"type": "UsageError", "msg", "usage"}}` on stdout (the human message stays on stderr), exit 2.
- A project whose `mode8.toml` `version` is newer than this Mode 8's format (or not a positive integer) raises `ProjectVersionError`, reported as a structured error by the CLI, MCP and Studio (409).
- `mode8 export --animations FILE` / `mode8_export(animations=...)`: animation timing from a JSON file or an asset sidecar (`frames.animations`), as Studio exports it.
- `phaser` exports also write `<name>_phaser_atlas.json`: the JSON-hash atlas plus a per-frame feet `anchor`, which Phaser applies as each frame's pivot (load it with `this.load.atlas`).
- Packaging: the version is single-sourced from `mode8.__version__`; PyPI metadata (classifiers, keywords, project URLs, SPDX license `AGPL-3.0-only AND MIT`); the palettes, Studio static files, ComfyUI workflows, Godot templates and `py.typed` ship in the wheel; a sane sdist (`MANIFEST.in`). `.github/workflows/release.yml` builds and `twine check`s the wheel and sdist on a `v*` tag and attaches them to a GitHub release with this file's section as notes (publishing to PyPI stays manual).
- CI: unit matrix on Python 3.11 / 3.12 / 3.13, a Lua job, wheel + sdist build with `twine check`, a clean-venv smoke test of the built wheel (`--version`, `schema`, `init --template`, `export`, `lint --quality`) and a core-only install that proves the `studio` / `mcp` commands fail with the install hint.
- Tests: a project-wide journal fuzz (every mutating operation interleaved with undo / redo), a round-trip matrix (every art type and starter asset through Aseprite, import and every stable export), a README test that runs every offline `mode8 ...` command of this README, and limit tests on every surface.
- README: a CPU-only / offline quickstart built on `mode8 init --template platformer`, and a *Stability & Versioning* section.

### Changed

- **Version 1.0.0**, `Development Status :: 5 - Production/Stable`.
- One canonical name per concept: every CLI flag is the kebab-case of the MCP parameter and the Studio body field (and the Python keyword) for the same concept (see *Breaking changes*); `tests/test_contract_v1.py` enforces it.
- MCP tool arguments are validated against each tool's own `input_schema` (types, enums, ranges, required, unknown arguments) before the tool runs; the gen `n`, export `fps` / `gif_scale` schemas gained a `maximum`.
- `Mode8Project` re-checks the project format whenever `mode8.toml` changes (inode / mtime / size), so a long-running Studio refuses writes after a version bump instead of trusting a cached check.
- `mode8 studio` binds its port before printing the ready document.
- README: final command names, the exit-code / envelope summary, absolute image URLs (so they render on PyPI), and the quickstart reorders `lint --fix` (which rewrites the sprite in place unless `--out` is given) after the checks, lints every asset against the palette it was made with, notes that `mode8 doctor` exits 1 while ComfyUI is unreachable and that `layers add --image-path` must match the canvas size. SKILL.md documents the v1 contract for agents: the envelope, how to react to each exit code and error type, `mode8 schema` as the source of truth, and the limits.

### Fixed

- Absurd sizes and counts no longer crash with `MemoryError` (exit 3): `--size 99999x99999` on `draft` / `tile` / `pixelize` / `gen` / `ui`, `init --default-size`, `--gif-scale 100000`, `--padding 100000`, huge frame counts or atlases, an oversized `autotile` base tile, and the MCP / Studio equivalents are an `InputError` naming the parameter (exit 2 / HTTP 400).
- Studio no longer answers a wrong method with `text/plain`, an unhandled exception with a traceback, or an invalid UTF-8 / huge-integer / deeply nested body with a 500.
- Studio pixel, master and outline writes no longer drop a misspelled conflict guard (`expected_hash`) silently: unknown fields are refused.
- `mode8 studio` on a busy port no longer prints a ready document before failing.
- `recolor --name a/b` is refused like every other invalid output name instead of being ignored.
- Missing input paths are reported uniformly as `NotFoundError` (exit 2) on every command (some were `FileNotFoundError`, exit 3).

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
