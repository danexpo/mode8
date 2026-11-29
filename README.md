# Mode 8

> **The SNES PPU had Modes 0–7. Mode 8 is the offline, agent-first, multi-genre pixel-art studio & pipeline.**

Mode 8 is a lightweight, AGPLv3-licensed Python CLI, MCP server, and interactive pixel-editor studio for creating crisp, authentic pixel art in **any genre** — side-view sprites, top-down RPG characters, dialogue portraits, 2:1 isometric assets, widescreen cutscenes & title screens, inventory icons, and seamless tiles & textures — plus deterministic pixel-locked animations, palette-swap variants, palette-locked VFX frames, autotiles, Aseprite files, engine-ready atlases, playable Godot 4 scenes with hitboxes, 2D lighting maps, HUD elements, and genre starter projects that run in Godot 4 — and for importing the sprite sheets, frame folders, and `.aseprite` files you already have. Everything runs on **100% local open-weight models** (ComfyUI + Apache-2.0 FLUX.2 Klein 4B or Z-Image-Turbo), designed so **coding agents and human artists can edit the exact same art together** on disk.

![The platformer starter (mode8 init --template platformer): a knight, a slime, castle tiles, torches, coins and a HUD on one palette, as Godot 4 renders it at 2x](https://raw.githubusercontent.com/danexpo/mode8/main/docs/images/starter_platformer.png)

---

## One Pipeline, Every Pixel Genre

Pick an art type (`mode8 gen --art-type …`, or the **Art type** selector and the New Asset **Starter presets** in `mode8 studio`) and Mode 8 supplies defaults for the preset, canvas size, color count, background keying, and outline. Every default can be overridden with an explicit flag. No palette is required: without `--palette` or `--colors`, `gen` builds an auto palette with the art type's color count.

| Art Type | What It Makes | Default Size | Auto Palette | Suggested Start (input · palette) |
| :--- | :--- | :---: | :---: | :--- |
| **`sprite`** | Side-view characters, enemies & bosses with zero-boiling animations | 64×72 | 16 | `adventurer_right` · `vibrant_16` |
| **`topdown`** | 3/4 top-down RPG heroes, NPCs & overworld objects | 48×48 | 16 | `topdown_hero` · `snes_16bit_overworld` |
| **`portrait`** | Dialogue portraits & character busts | 96×96 | 32 | text prompt (or `portrait_bust` + `kleinedit`) · `cutscene_painterly_48` |
| **`isometric`** | 2:1 isometric blocks, towers & buildings | 96×96 | 24 | text prompt (or `isometric_block` + `kleinedit`) · `isometric_terracotta` |
| **`scene`** | Widescreen cutscenes, backdrops & title screens | 240×135 | 48 | text prompt · `cutscene_painterly_48` |
| **`icon`** | Inventory & ability icons | 32×32 | 16 | text prompt · `vibrant_16` |

Terrain, props, UI, and fonts don't need a GPU: `mode8 tile`, `mode8 autotile`, `mode8 ui`, and `mode8 font` draw them deterministically from the palette's named material ramps. The dark 8-bit gothic look is still one palette away: the eight classic `nes_*` palettes ship alongside 16-bit, pastel, neon, handheld, 1-bit, painterly, and isometric sets (see [Bundled Palettes, Drafts, Rigs & Tiles](#bundled-palettes-drafts-rigs--tiles)).

---

## What's New in 1.0

Mode 8 1.0 raises the quality bar of everything it draws and pins down its public contract. Every breaking change is numbered in [`CHANGELOG.md`](https://github.com/danexpo/mode8/blob/main/CHANGELOG.md).

- **Sprites that read as pixel art** — `mode8 gen` repaints a shaded pose blockout, finds each render's own pixel grid and resamples one color per art pixel, then clusters colors in OKLab: onto your palette, or into an auto palette when you give none. Candidates are ranked by measured rules (`grid`, `fidelity`, `orphan_ratio`, `key_residue`, `frame_border`, ...), and the match with the draft's silhouette is reported as an advisory `pose_match`.
- **Redrawn procedural art** — all 20 draft archetypes are shaded blockouts at twice the old size (knight 64×72). Terrain has seamless variants and side-view platformer pieces. UI kits and a new 5×9 pixel font are drawn too, everything from the palettes' named material ramps.
- **Godot that just works** — exports reference their PNGs by relative paths and render crisp in any project. Scenes autoplay with the body fitted to the feet, and TileSets carry collision. `mode8 init --template` writes a runnable Godot 4 game for every starter.
- **A CLI for people and agents** — a short human summary on a terminal and the JSON envelope when piped (`--json` / `--human`). `mode8 list` shows every name a flag accepts, and errors suggest the fix.
- **A redesigned Studio** — a tool rail and docks, a checker backdrop, a timeline with `Play`, and live job progress. Undo never deletes an asset by accident.
- **One contract** — the same error envelope on every surface (`{"ok": false, "error": {"type", "msg", ...}}`) and stable exit codes: `0` ok, `1` a check failed, `2` bad input, `3` runtime/backend error. Each concept has one name, limits are documented, and there is a typed Python API (`mode8.__all__`). `mode8 schema` describes 27 subcommands, 28 MCP tools and 46 Studio routes as one golden-tested JSON document.

---

## Stability & Versioning

Mode 8 follows [Semantic Versioning](https://semver.org/): patch releases fix bugs, and minor releases add features.

- **Never changed without a new major version:** the error envelope, the exit codes, and one name per concept.
- **Other breaking changes** happen only when output quality or a clear interface needs them. [`CHANGELOG.md`](https://github.com/danexpo/mode8/blob/main/CHANGELOG.md) lists each one under **Breaking changes**, and a retired CLI flag still answers with a usage error that names its replacement.
- **Not part of the contract:** the exact pixels Mode 8 draws. Output is deterministic for a given version, but the art keeps improving.

The full, generated contract is [`docs/CONTRACT.md`](https://github.com/danexpo/mode8/blob/main/docs/CONTRACT.md); the machine-readable source of truth is `mode8 schema`.

| Format | Stability |
| :--- | :---: |
| `atlas`, `gif` (core exports) | stable |
| `godot`, `godot_scene`, `normal`, `emission` (Godot 4) | stable |
| `pixi`, `phaser`, `love2d`, `css`, `indexed` (engines) | stable |
| `unity` (`<name>_atlas.png.meta`) | **experimental** |
| `mode8 autotile` (`godot`, `tiled`), `mode8 ui` (`png`, `json`, `godot`), `mode8 font` (`png`, `fnt`, `json`) | stable |
| Project format (`mode8.toml` `version = 1`, sidecars, layer stacks, journal) | stable |
| Quality metrics (`mode8 lint --quality`) / the quality `score` | stable / **experimental** |

---

## Starter Projects

`mode8 init DIR --template NAME` builds a small game slice on the CPU in seconds: a hero with animation frames, an enemy, terrain, props, a UI kit, and a font. It also writes a Godot 4 project that plays the slice (see [Genre Starter Projects](#genre-starter-projects-mode8-init---template)). Each starter's `preview.png` matches Godot's render pixel for pixel. The platformer is at the top of this page; here are the other three:

**`topdown`** · `snes_16bit_overworld` · 32×32 tiles

![The top-down starter: a hero on a dirt path through a meadow with a pond, trees, a signpost, a chest and a slime](https://raw.githubusercontent.com/danexpo/mode8/main/docs/images/starter_topdown.png)

**`isometric`** · `isometric_terracotta` · 40×20 tiles

![The isometric starter: a village square with a house, a tower, trees, a chest and the hero](https://raw.githubusercontent.com/danexpo/mode8/main/docs/images/starter_isometric.png)

**`scifi`** · `cyberpunk_neon` · 32×32 tiles

![The sci-fi starter: a mech on hull-panel decks in a station corridor, with a blob, energy cells, a ledge and a bulkhead door](https://raw.githubusercontent.com/danexpo/mode8/main/docs/images/starter_scifi.png)

---

## Why Mode 8?

Standard AI image generators break down in real 2D game production for four predictable reasons:

| Failure Mode | Why It Happens | How Mode 8 Solves It |
| :--- | :--- | :--- |
| **Wrong facing / chaotic scale** | Text-only prompts ignore pose, facing, perspective, and hitboxes. | **Draft-Guided Generation (`mode8 draft` → `mode8 gen`):** Start from a shaded archetype pose blockout (side-view, top-down, portrait, isometric, mech, or ship), or turn a concept render into one with `mode8 draft --source`. `gen` repaints it in the same pose and size, and `pose_match` plus a mirrored-facing check (`mode8 lint --draft`) report how close it stayed. |
| **Animation "boiling"** | Diffusing each walk/attack frame independently mutates faces, hoods, and colors every frame. | **Pixel-Locked Part Articulation (`mode8 anim` / `mode8 parts`):** Diffuse *one* approved master sprite, then articulate proportional bands or painted part-label maps (`parts.png` + `rig.json`) with sparse non-destructive per-frame hand-edit overrides. |
| **Upscaled mush, halos & muddy blacks** | Diffusion renders are not on a pixel grid; quantizing before keying snaps the background into the sprite; `#000000` interiors melt into dark skies. | **Grid-Aware Pixelization + Measured Gates:** `gen` finds each render's own pixel grid and resamples one color per art pixel. It keys the measured background (gaps between the legs too) *before* clustering colors in OKLab, and adds a 1px outline only where the art has none, in its darkest color. Interior palettes ban `#000000`. Candidates that fail a measured rule (`grid`, `fidelity`, `orphan_ratio`, `key_residue`, `frame_border`, ...) are ranked down and named on the review sheet. |
| **Noisy tiny tiles & UI** | Diffusion struggles on 8px–16px bricks, grass, stairs, weapons, and pickups. | **Deterministic Tile/Autotile/Export Kit (`mode8 tile`, `autotile`, `ui`, `export`, `aseprite`):** Palette-locked terrain with seamless variants and side-view platformer pieces, and 16/47-tile blob autotiles with collision. The kit also writes packed atlases, Godot 4 `SpriteFrames.tres` / `TileSet.tres`, Tiled `.tsx`, `.aseprite`, GIFs, and 9-slice UI kits. |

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

![Mode 8 Studio Pixel-Editor & AI Workbench](https://raw.githubusercontent.com/danexpo/mode8/main/docs/images/studio_gui.png)

Starts a localhost-only (`127.0.0.1`) pixel studio with:
- One-click **Starter presets** in the New Asset dialog — `Sprite` (64×72), `Top-down` (48×48), `Portrait` (96×96), `Isometric` (96×96), `Scene` (240×135), `Icon` (32×32), `Tile` (64×64) — that fill in the canvas size, archetype draft, and palette (all still freely editable)
- A **UI kit** option in the New Asset dialog that creates a palette-locked 9-slice piece (`dialog_box`, `panel`, `button`, `slot_frame`, `health_bar`) in the `bevel`, `flat`, `rounded`, or `scifi` style, at the kind's default size; the asset records its kind, style, state, and 9-slice margins under `ui` in its sidecar
- A **Generate** tab that works with a local ComfyUI:
  - `Create` repaints the draft (or draws from the prompt), and `Repaint region` regenerates a masked area while keeping pinned pixels.
  - An **Art type** selector applies each kind of art's defaults. `Advanced` holds the preset, seed, style reference, colors (the palette, or an auto palette of N colors), background, color matching, dither, and tiling.
  - Jobs show their stage, step, and elapsed time, and candidates stream into a tray as they finish (`Use this` keeps one).
  - A failed job explains the next step in plain words. Everything else works 100% offline with no GPU/ComfyUI.
- **Candidate compare** — pin a candidate over the canvas, drag the wipe divider between candidate and current art, or hold `\` to see the art under it
- Canvases from 16×16 icons up to 480×270 title screens that fit the stage on desktop, tablet, and phone; the mouse wheel pans and `Ctrl`+wheel zooms
- An integer-zoom, nearest-neighbor Canvas2D editor with indexed palette locking and a tool rail:
  - pencil (`B`), eraser (`E`), fill (`G`), shade (`U`)
  - line (`L`), rectangle (`R`, `F` toggles filled)
  - select (`Q`), eyedropper (`I`)
  - mask (`M`) and pin (`P`)
  - `D` dither and `X` mirror toggles
- **Marquee Select & transform (`Q`)** — drag a box, drag inside it to lift and move the pixels, nudge with the arrow keys (`Shift` = 8px), `Ctrl/Cmd+C` / `X` / `V` through a clipboard that survives frame and asset switches, `Shift+H` / `Shift+V` to flip, `Delete` to clear, `Enter` (or a click outside) to commit as one undo step, `Esc` to cancel. On touch screens the same actions appear as `Copy` / `Paste` / `Flip H` / `Flip V` / `Clear` / `Done` buttons above the canvas
- **3×3 Tiled Canvas (`T`)** — a wrap preview that switches on automatically for `tile` assets: paint on any of the nine copies, strokes that leave one edge continue from the opposite one, and `Offset ½` (plus 1px wrap-shift arrows) moves the seams to the middle where they are easy to fix — master, layers, pins, and parts shift together as one undo step
- **Live Palette Editor & Ramp Builder** — the edit button in the Palette panel opens the selected palette as a working copy:
  - Click a chip to recolor it with the color picker or a hex field, move it earlier or later, or remove it.
  - `Add color` adds a new color, `Add primary` adds the primary ink, and `Add ramp` grows a 4-step hue-shifted shading ramp around any color (shadows drift cooler, highlights warmer).
  - `Save` writes a project palette to `palettes/<name>.gpl`. A bundled palette is saved as `<name>_custom`, never overwritten.
  - `Save and apply` also remaps the open asset onto it.
  - `#000000` stays reserved for the 1px outer outline.
- **Palette `.gpl` / `.hex` import** — `Import` (or dropping a file onto the Palette panel) adds a GIMP `.gpl` or a `.hex` color list to the project and selects it; pure black entries are dropped and reported
- **Live Swap Preview** — under `Swap palette`, tick `Preview` to see the chosen palette (or the palette being edited) remapped onto the canvas and the preview with the selected color matching and dither. Nothing is written until `Swap`: unticking, painting, or switching assets returns to the real pixels, and the undo history is untouched
- **Shading & clean-line kit** — a `Perfect` toggle for pixel-perfect 1px strokes (no doubled corner pixels on diagonals and curves), a ramp-aware **Shade brush (`U`)** that steps each touched pixel one palette-ramp step darker per stroke (right-drag, or its `Lighten` option, goes lighter) without ever leaving the locked palette, and a palette **Replace** button that recolors every secondary-ink pixel on the layer to the primary ink in one undo step
- `Master`, `Draft`, `Parts` (painted rig label map), `Pins` (hand-painted pixels preserved across AI regen), and non-destructive `Frame` override layers
- A **Layers panel** for multi-layer assets — eye toggle, double-click rename, opacity slider, and add / duplicate / delete / move up / move down / merge down / flatten — composited live on the canvas, with a confirmation before any edit that would flatten the stack
- A **Checks** tab that reports whether the asset is Ready or Needs attention in plain words, meters for how well the art matches its draft (and the mirrored draft), and an optional `Craft checks` toggle for stray pixels, jaggies, and ramps
- A floating 1×/2×/4× preview, a collapsible timeline with `Play` and onion skin, and four backdrops cycled with `K` (checker by default, night sky, charcoal, light)
- An **Export** tab with one-click `Atlas`, `Godot`, and `GIF` output, plus opt-in `Aseprite` (`.aseprite`, and `<name>_layers.aseprite` for layered assets), `Godot Scene` (`.tscn` + hitboxes), `Normal Map`, and `Emission Map` checkboxes with an emission preset selector. Godot resources reference their PNGs by relative paths, so the export folder can go anywhere in a Godot project
- Engine formats grouped in the Export tab: **Godot**, **Web** (`PixiJS`, `Phaser`, `CSS Sprite`), and **Other** (`LÖVE`, `Indexed PNG`, and `Unity`, tagged *experimental*), with an **Indexed palette** picker and a Unity **Pixels per unit** field. Text exports (`.lua`, `.css`, `_demo.html`, `.meta`, `.hex`, `.fnt`) download as plain-text attachments, so an exported demo page never runs inside the Studio
- Responsive drawers, touch painting, and pinch-to-zoom on tablets and phones
- Live file-watch sync (`watchfiles` + WebSockets) with content-addressed undo/redo so humans and AI coding agents co-edit the same project safely (Undo never deletes an asset by accident)

### Connect Coding Agents via MCP (`mode8 mcp`)
```bash
mode8 mcp
```
Runs a stdio MCP server exposing 28 Mode 8 tools directly over the in-memory Python engine — returning structured JSON **plus inline PNG `ImageContent` previews** so vision-capable coding agents inspect drafts, contact sheets, animation strips, and atlases natively.

| MCP Tools | Purpose |
| :--- | :--- |
| `mode8_draft`, `mode8_gen`, `mode8_anim`, `mode8_tile`, `mode8_export`, `mode8_lint`, `mode8_pixelize`, `mode8_doctor`, `mode8_verify` | The file-based pipeline: draft → generate → lint → animate → export → verify. `mode8_draft` takes `source` (a concept render to turn into a draft); `mode8_gen` takes `prompt_mode`, `min_pose_match`, `backend_wait`; `mode8_lint` takes `art_type` (the measured quality-bar rules) and `min_pose_match`; `mode8_lint` / `mode8_verify` take `quality` / `quality_rules`; `mode8_tile` takes `variant` / `variants`; `mode8_anim` / `mode8_fx` take `sheet_cols`. |
| `mode8_check_animation` | Deterministic animation stability report: per-frame bounding box, foot-plant drift, center drift, and size jitter against the idle frame, with exact re-plant offsets. |
| `mode8_recolor`, `mode8_fx` | Palette-swap variants (and the Godot palette-swap shader) and palette-locked VFX frame strips. |
| `mode8_import`, `mode8_maps` | Import a sprite sheet, frame folder, or Aseprite file as a project asset; build normal maps and emission masks for sprite frames. `mode8_export` also takes the `godot_scene`, `normal`, and `emission` formats. |
| `mode8_export` engine formats | `formats` also accepts `pixi`, `phaser`, `love2d`, `css`, `indexed`, and `unity` (experimental), with `palette` (the `indexed` color table), `pixels_per_unit`, and `guid_namespace` (Unity). Each engine's report sits under its format name, with a `stability` tag. |
| `mode8_ui`, `mode8_font` | Palette-locked 9-slice UI kit (`kinds`, `style`, `materials`, `font`, `formats`, or `source` + `margins` to re-export a hand-edited piece) and the BMFont pixel-font export (`color`, `outline`, `shadow`, `scale`, `mono`). |
| `mode8_project_init` | Scaffold a starter project (`template`: `platformer`, `topdown`, `isometric`, `scifi`) with deterministic assets, each journaled as `create_asset`, and a runnable Godot 4 project (`godot.main_scene`). |
| `mode8_project_info`, `mode8_project_get_asset` | Open a `mode8.toml` project and read an asset exactly as the Studio sees it (size, palette, art type, master SHA-256, frames, overrides, undo state). |
| `mode8_project_create_asset`, `mode8_project_save_master`, `mode8_project_save_override` | Journaled `agent` edits to the same files the Studio edits. Pass `expected_sha256` so a concurrent human edit raises a conflict instead of being overwritten; `respect_pins` keeps hand-pinned pixels. |
| `mode8_project_layers`, `mode8_project_save_layer`, `mode8_project_edit_layers` | Read a layer stack (per-layer SHA-256 and previews), paint or add one layer, and init / set / reorder / delete / duplicate / merge down / flatten. `mode8_project_save_master` refuses layered assets unless `on_layers="flatten"`. |
| `mode8_project_history`, `mode8_project_undo`, `mode8_project_redo` | The shared operation journal across human, agent, and CLI edits — every write is reversible. |

### CPU-Only / Offline Quickstart (no ComfyUI, no GPU, no network)

Everything except `mode8 gen`, `mode8 inpaint`, `mode8 cast` (without `--dry-run`) and `mode8 setup` runs on the CPU. A genre starter project gives you finished, palette-locked art to try the whole toolchain on right away. Every command below uses the starter's palette, `nes_master_gothic`:

```bash
# 1. A starter project: hero (+ animation frames), slime, tiles, props, a UI kit, a font and a Godot 4
#    project that plays them, all CPU-made
mode8 init ./my-platformer --template platformer

# 2. Lint the hero against the project palette (+ the advisory quality checks)
mode8 lint my-platformer/assets/hero/master.png --palette nes_master_gothic --quality

# 3. Export the hero's frames, with the animation timing recorded in its sidecar
mode8 export my-platformer/assets/hero/frames --out-dir my-platformer/exports/hero --name hero \
  --formats atlas,godot,gif,godot_scene,pixi,phaser \
  --animations my-platformer/assets/hero/master.m8.json --master my-platformer/assets/hero/master.png

# 4. A palette-swap variant of every frame, and a batch lint of the hero's files
mode8 recolor my-platformer/assets/hero/frames --out-dir my-platformer/exports/hero_bone \
  --target-palette nes_bone_knight
mode8 verify --assets-dir my-platformer/assets/hero --palette nes_master_gothic --check-anim

# 5. New art without a GPU: a pose draft, a tile, and a VFX strip in the same palette
mode8 draft slime --palette nes_master_gothic --out my-platformer/drafts/blob.png
mode8 tile sword --palette nes_master_gothic --out my-platformer/drafts/sword.png
mode8 fx --kinds explosion --palette nes_master_gothic --size 32x32 --out-dir my-platformer/exports/fx
```

Play it with `godot -e --path my-platformer/godot` (Godot 4: the editor imports the art on first open, then press F5), and open it in the pixel editor with `mode8 studio ./my-platformer`: painting, layers, palettes, checks, animation and export all work offline (only the Generate tab needs ComfyUI). `mode8 verify ... --check-anim` (step 4) additionally checks every animation's frames for foot-line drift and bounding-box jitter against `idle`. Animations that leave the ground on purpose (`jump`, `fall`, `hurt`, `hit`, `knockback`) are only checked for horizontal drift; the skipped vertical check is listed under `skipped_checks`, so the starter's frames pass.

### End-to-End CLI Workflow
```bash
# 0. Initialize a project & check local ComfyUI readiness
#    (`mode8 doctor` exits 1, with "pass": false and the reason under "failure", while ComfyUI is unreachable)
mode8 init ./my-game-art
mode8 doctor
# ComfyUI address for gen / inpaint / cast / doctor / studio: --comfy-url URL, else the COMFY_URL environment
# variable, else comfy_url in the nearest mode8.toml (at or above the current directory), else http://127.0.0.1:8188
# Optional: download Apache-2.0 FLUX.2 Klein 4B weights into your ComfyUI folder
mode8 setup --comfy-dir /path/to/ComfyUI --preset kleinedit --dry-run

# 1. Draw a shaded pose blockout (CPU, instant; knight_right is 64x72)
mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png

# 2. Repaint it into a master sprite on a local ComfyUI. Describe the subject only: the draft fixes the
#    pose and size, and gen wraps the prompt in its repaint instruction (--prompt-mode raw sends it as is)
mode8 gen "knight in a crimson cloak with a steel helmet and a sword" \
  --preset kleinedit \
  --draft drafts/hero.png \
  --palette nes_crimson_hero \
  --n 3 \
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
mode8 export assets/hero --out-dir exports --name hero --formats atlas,godot,gif
mode8 aseprite export assets/hero --out exports/hero.aseprite --palette nes_crimson_hero

# 5a. The same frames for PixiJS, Phaser 3, LÖVE, CSS, and an indexed-palette PNG
mode8 export assets/hero --out-dir exports/web --name hero \
  --formats pixi,phaser,love2d,css,indexed --palette nes_crimson_hero

# 5b. Playable Godot 4 scene (pivot, hurtboxes, attack hitboxes) + normal & emission maps
mode8 export assets/hero --out-dir exports --name hero \
  --formats atlas,godot,gif,godot_scene,normal,emission \
  --parts parts/hero_parts.png --master assets/hero.png --facing right
mode8 maps assets/hero.png --out-dir exports/hero_maps --parts parts/hero_parts.png

# 6. Deterministic palette-swap variants + a Godot 4 palette-swap shader (CPU, no diffusion)
mode8 recolor assets/hero --out-dir exports/hero_bone --target-palette nes_bone_knight
mode8 recolor assets/hero --out-dir exports/hero_swap --name hero --shader \
  --variants bone=nes_bone_knight,ember=nes_ember_beast

# 7. Deterministic palette-locked VFX frames (sprite-derived & standalone)
mode8 fx --kinds hitflash,dissolve,afterimage --source assets/hero.png --palette nes_crimson_hero \
  --out-dir assets/hero_fx --prefix hero --sheet shots/hero_fx.png
mode8 fx --kinds explosion,sparkle,slash_arc --palette nes_flame_prop --size 32x32 \
  --frame-count 6 --seed 7 --out-dir assets/fx

# 8. Deterministic tiles, 16/47-tile blob autotiles, Godot TileSet & Tiled TSX
mode8 tile sword --palette nes_master_gothic --out assets/sword.png
mode8 autotile brick --palette nes_cobalt_brick --layout blob47 --out-dir exports/terrain

# 8b. 9-slice UI kit (Godot Theme included) & BMFont pixel font
mode8 ui --kinds all --palette nes_master_gothic --style bevel --out-dir exports/ui
mode8 font --out-dir exports/font --outline '#000000' --scale 2

# 9. Style-locked multi-character cast batching
mode8 cast cast.json --out-dir exports/cast --dry-run

# 9b. Import art you already have into the project (sheet, frame folder, or .aseprite)
mode8 import sheets/slime_strip.png --project-root . --name slime --cell-size 16x16
mode8 import art/wolf.aseprite --project-root . --name wolf

# 9c. Layer stacks: keep Aseprite layers on import, edit layers, export them back
#     (`layers add --image-path` must be a PNG of exactly the asset's canvas size, here 24x16)
mode8 import art/wolf.aseprite --project-root . --name wolf_layered --layers keep
mode8 layers add --project-root . --asset wolf_layered --image-path art/scar.png --name Scar
mode8 aseprite export --project-root . --asset wolf_layered --layered --out exports/wolf_layers.aseprite

# 10. Lint, advisory quality checks & batch verification (all against the hero's palette)
mode8 lint assets/hero.png --size 64x72 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --quality
#     (--include-root: the frames sit directly in assets/hero/ instead of in a frames/ subfolder)
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --check-anim --include-root

# 11. Auto-fix last: --fix rewrites the sprite IN PLACE unless you pass --out, so write a copy and
#     review it (the frames in assets/hero/ were made from the unfixed master)
mode8 lint assets/hero.png --palette nes_crimson_hero --fix --out assets/hero_fixed.png
```

On a terminal every subcommand prints a short human summary. Piped or redirected, as in scripts and agents, it prints one machine-readable JSON object on stdout instead: `"ok": true` on success, `{"ok": false, "error": {"type", "msg", ...}}` on failure. `--json` / `--human` (anywhere on the line, or `MODE8_FORMAT=json|human`) picks one explicitly.

Exit codes are stable:
- `0` pass.
- `1` lint/check failure (the report's top-level `"pass"` is `false`).
- `2` bad input: a CLI usage error, an invalid value, a missing input file or asset, or a malformed JSON / image input. `error.type` is `UsageError`, `InputError`, or one of its subclasses (`NotFoundError`, `AssetExistsError`, ...).
- `3` runtime/backend error: IO, ComfyUI (`BackendError`), conflicts, or something unexpected.

Errors carry a `hint`, and a mistyped value also gets `suggestions`. The key `error` only ever appears in that failure envelope; a failure *reported* inside a success document (a doctor probe, a Studio job, a candidate) is `failure: {"type", "msg"}`. Sizes and counts have documented caps (canvas sides up to 1024, `--gif-scale` up to 16, `--padding` up to 64, at most 256 frames per export, ...); a value over a cap is an `InputError` with `error.param` naming the option. `mode8 schema` prints every command, flag, MCP tool, Studio route, exit code, format and limit as one JSON document, the source of truth for scripts and agents (rendered as [`docs/CONTRACT.md`](https://github.com/danexpo/mode8/blob/main/docs/CONTRACT.md)).

### Any Genre in One Command (`mode8 gen --art-type`)
```bash
# Top-down RPG hero: draft-guided (48x48), 16-bit overworld palette
mode8 draft topdown_hero --palette snes_16bit_overworld --out drafts/hero_td.png
mode8 gen "young adventurer in a green tunic and brown boots" \
  --art-type topdown --draft drafts/hero_td.png --palette snes_16bit_overworld --out assets/hero_td.png

# Dialogue portrait (96x96; no --palette, so an auto palette of 32 colors)
mode8 gen "smiling innkeeper in warm candlelight" \
  --art-type portrait --out assets/innkeeper_portrait.png

# 2:1 isometric building (96x96)
mode8 gen "small cottage with a terracotta roof" \
  --art-type isometric --palette isometric_terracotta --out assets/cottage_iso.png

# Widescreen title screen at 480x270 with a 32-color auto palette (no .gpl needed)
mode8 gen "ancient lighthouse on a cliff at sunset" \
  --art-type scene --size 480x270 --colors 32 --out assets/title_screen.png

# Inventory icon (32x32)
mode8 gen "blue mana potion in a round flask" \
  --art-type icon --palette vibrant_16 --out assets/icon_potion.png
```

| `mode8 gen` Flag | Values | Effect |
| :--- | :--- | :--- |
| `--art-type` | `sprite`, `portrait`, `isometric`, `topdown`, `scene`, `icon` | Asset-type profile supplying the preset, size, color count, background, and outline defaults. Explicit flags always win. |
| `--size WxH` | each side 1–1024 | The size to aim for: finer art is reduced to it (line-preserving), never upsampled. Default: the `--draft` size, else the art type's. |
| `--palette` | bundled name, project palette, or `.gpl` | Map the render's color clusters onto this palette; `palette_fit` in the report says how well it holds them. Without it, `gen` builds an auto palette. |
| `--colors N` | positive integer | Number of color clusters: the auto palette's size (default: the art type's 16, 24, 32, or 48), or with `--palette` how many clusters map onto it. |
| `--prompt-mode` | `auto` *(default)*, `raw` | `auto` wraps a draft-guided prompt in the repaint instruction; `raw` sends the prompt as written. |
| `--min-pose-match` | 0–1 | Fail a candidate whose silhouette matches `--draft` less than this. Default: `pose_match` is only reported. |
| `--metric` | `oklab` *(default)*, `redmean` | Color distance used to map clusters onto `--palette` (`oklab` is perceptual; `redmean` is the fast classic). |
| `--dither` | `none` *(default)*, `bayer4`, `bayer2`, `checker` | Ordered dithering, applied only on smooth gradients. |
| `--tile-x`, `--no-tile-x`, `--tile-y`, `--no-tile-y` | — | Enable or disable seamless horizontal and/or vertical wrapping (useful for scrolling backdrops). |
| `--bg` | `corners`, `none`, `opaque` | `corners` keys the flat background to alpha; `none` uses the art type's default; `opaque` never keys (scenes, portraits). |
| `--outline-black`, `--no-outline-black` | — | By default a 1px outline is added only where the art has none, in its darkest color. `--outline-black` draws it in `#000000`; `--no-outline-black` never adds one. |
| `--key-color` | `auto` *(default)*, `magenta`, `green`, `cyan`, `blue`, `yellow`, `orange`, `#rrggbb` | Chroma-key background color. `auto` picks the candidate furthest (OKLab) from every palette color, so the key never collides with the sprite's own colors. |
| `--no-despill` | — | Keep key-blended edge pixels. By default the 1px silhouette fringe tinted by the key color is removed (or restored to its interior color) before colors are clustered. |
| `--backend-wait S` | seconds *(default 30)* | How long a ComfyUI that stopped answering gets to come back. Candidates render one at a time; finished ones are kept, and with none finished the run fails with a `BackendError` that says how to restart ComfyUI. |

### Palette-Swap Variants (`mode8 recolor`)

`mode8 recolor` remaps sprites color-for-color onto another palette, keeping the light-to-dark order of the colors, so variants stay pixel-identical in shape and need no regeneration. Inputs are PNG files or directories of frames.

| `mode8 recolor` Flag | Effect |
| :--- | :--- |
| `--target-palette PALETTE` | Target palette (bundled name or `.gpl` path). Writes the recolored PNGs to `--out-dir`. |
| `--source-palette PALETTE` | Source palette: its ramps are mapped ramp to ramp. Default: the sprites' own opaque non-black colors, each mapped by its lightness to the closest hue of the target, so a lighter color never lands darker. |
| `--color-map MAP.json` | Explicit color map `{"#rrggbb": "#rrggbb"}` instead of (or on top of) the automatic ramp mapping. |
| `--shader` | Also write `<name>_palettes.png` (lookup texture), `<name>_palette_swap.gdshader`, and `<name>_palette_swap.tres` (`ShaderMaterial`) for Godot 4; set the material's `variant_index` to switch palettes at runtime. |
| `--variants name=palette[,...]` | Named palettes baked into the shader lookup texture (default: the `--target-palette`). |
| `--name`, `--godot-res-prefix` | Base name of the shader exports, and how they reference their files (default: relative paths; `res://...` for absolute ones). |

### Deterministic VFX Frames (`mode8 fx`)

`mode8 fx --kinds <a,b,...> --out-dir <dir>` writes `<prefix>_<kind>_NN.png` frames (just `<kind>_NN.png` without `--prefix`) with binary alpha and no off-palette colors, so they pass `mode8 lint` against the same palette and export like any other frame directory.

| Kind | Needs `--source` | Effect |
| :--- | :---: | :--- |
| `hitflash`, `dissolve`, `spawn`, `shatter`, `afterimage`, `outline_pulse` | yes | Derived from a master sprite and reusing only its colors (plus `--palette` when given). |
| `impact`, `slash_arc`, `explosion`, `smoke_puff`, `sparkle` | no | Drawn from scratch on a `--size WxH` canvas, palette-mapped with a crisp 1px outline. |

Shared flags: `--frame-count N` (default 6), `--seed N` for reproducible variation, `--prefix`, and `--sheet` for a zoomed contact sheet.

### Import Existing Art (`mode8 import`)

`mode8 import <source> --name <asset>` turns art made elsewhere into a project asset (`assets/<name>/` with a master, frames, and an animation map), ready for the Studio, per-frame overrides, and every export format. The project (`--project-root`, default `.`) is initialized if needed.

| Source | How It Is Read |
| :--- | :--- |
| `.ase` / `.aseprite` | Composited frames; tags become animations, and each tag's fps comes from its frame durations. |
| Folder of PNG frames | Natural-sorted; one leading `<asset name>_` is stripped from each file stem (`hero_walk_0.png` → `walk_0` for `--name hero`) and animations are inferred from the frame names. |
| PNG sprite sheet or strip | Cut into cells by `--cell-size WxH` or a `--cols` × `--rows` grid (square strips are detected automatically), honoring `--margin` and `--spacing`; fully transparent cells are skipped unless `--keep-empty`. |

Other flags: `--frame-names a,b,c` (one per imported frame), `--master-frame` (default `idle`, else the first frame), `--fps` for PNG sources, `--art-type`, and `--palette` to lock an existing bundled or project palette. Without `--palette`, a `.gpl` is extracted from the imported pixels into the project's `palettes/` folder. Pure black (`#000000`) is left out of that extracted `.gpl` — it stays reserved for the 1px outer outline — while the black pixels in the imported art itself are untouched.

### Gameplay Boxes, Godot 4 Scenes & 2D Lighting (`mode8 export`, `mode8 maps`)

`mode8 export --formats` accepts three opt-in formats next to the default `atlas,godot,gif`:

| Format | Writes | Notes |
| :--- | :--- | :--- |
| `godot_scene` | `<name>.tscn` (plus the atlas and `SpriteFrames.tres` it instances, and `mode8_actor.gd` for a character) | `CharacterBody2D` + `AnimatedSprite2D` that autoplays `idle`, on one shared feet pivot measured on the idle frame (no foot sliding between animations), a body `CollisionShape2D` fitted to the feet, and a `Hitbox` `Area2D` enabled by an `AnimationPlayer` only on active attack frames (`attack`, `fire`, `cast`, `flare`, `slash`, `strike` — never `windup`). With `atlas` in the same export, the pivot and per-frame hurtboxes / hitboxes are also embedded in the atlas JSON. |
| `normal` | `<name>_atlas_n.png`, `<name>_lit.tres`, `<name>_lit_frames.tres` | Normal-map atlas bevelled from each silhouette, with interior relief from the art's own shading, and quantized into a few light directions so `Light2D` shading stays crisp. It comes with a `CanvasTexture` pairing it with the diffuse atlas (nearest filtering) and a lit `SpriteFrames`. |
| `emission` | `<name>_atlas_e.png`, `<name>_emission.gdshader`, `<name>_emission.tres` | Emission mask of the glowing pixels, with an additive `canvas_item` shader and a ready `ShaderMaterial`. |

Tuning flags:
- `--parts PARTS.png` (with `--master`) derives hurtboxes from body parts and hitboxes from weapon parts, and bevels each part separately.
- `--facing left|right` places the strike box when there is no part map.
- `--scene-kind auto|character|static|sprite` picks the scene root (`--no-actor-script` leaves out `mode8_actor.gd`).
- `--bevel` (default `auto`, sized from the sprite), `--relief` (2.0; 0 = flat bevel only), `--strength` (2.0), and `--levels` (8) shape the normals.
- `--emissive` selects what glows (next section).

**Where the files go in Godot:** the `godot`, `godot_scene`, `normal`, and `emission` formats write `.tres` / `.tscn` resources that point at their textures by paths relative to each resource. Copy the export folder anywhere in your Godot project (`res://art/hero/`, say) and it loads as it is. Textures are wrapped in nearest-filtered `CanvasTexture`s, so they stay crisp even in a project left on Godot's default filter. To write absolute paths instead, pass `--godot-res-prefix res://art/hero` with the folder the files will live in.

`mode8 maps <png-or-dir>... --out-dir DIR` writes the same maps per sprite instead of per atlas — `<stem>_n.png` and `<stem>_e.png` — with the same `--parts`, `--bevel`, `--relief`, `--strength`, `--levels`, and `--emissive` flags, for engines other than Godot or for custom packing.

### Emission Presets (`--emissive`)

| Value | What Glows |
| :--- | :--- |
| `auto` *(default)* | Bright, saturated accents (gems, neon, flames) — foliage-safe, so grass and leaves stay unlit |
| `neon` | Cool neon and magic hues (cyan, blue, violet, magenta) |
| `flame` | Warm fire, embers, and gold |
| `none` | Nothing (must stand alone) |
| `#rrggbb,...` | Exactly these colors; combine with presets, e.g. `neon,#ffcc00` |

Presets only light pixels above `--emissive-min-chroma` (OKLab chroma, default 0.13) and `--emissive-min-lightness` (0–1, default 0.58), and glowing regions smaller than 4 px are dropped; `--emissive-exclude '#rrggbb,...'` keeps colors such as bright skin or UI dark. Reports include `emissive_coverage`, and an `emission_coverage_high` warning appears when more than 25% of the opaque pixels glow. The same flags work on `mode8 export` and `mode8 maps` (and as `emissive`, `emissive_min_chroma`, `emissive_min_lightness`, `emissive_exclude` over MCP).

### Layer Stacks (`mode8 layers`)

Any project asset can become a stack of up to 32 layers stored in `assets/<name>/layers/`. `master.png` is always the flattened stack, so every export, lint, and animation step keeps working unchanged, and each layer operation is one undoable journal entry shared with the Studio and MCP.

| Command | Effect |
| :--- | :--- |
| `mode8 layers list` | Print the stack (bottom → top) with per-layer `sha256` and the `master_sha256` (the MCP `mode8_project_layers` shape). |
| `mode8 layers add [--image-path PNG] [--name] [--opacity] [--visible \| --hidden] [--position top\|bottom\|above:ID\|below:ID]` | Add a layer (blank unless `--image-path`); a flat asset becomes a stack first. |
| `mode8 layers set --layer-id ID [--image-path PNG] [--name] [--opacity] [--visible \| --hidden]` | Change a layer's pixels or properties. |
| `mode8 layers delete --layer-id ID` / `merge-down --layer-id ID` | Delete a layer (never the last one) or merge it into the layer below. |
| `mode8 layers reorder --order a,b,c` / `flatten` | Reorder the whole stack (bottom → top), or drop it and keep the flattened master. |

Every `mode8 layers` command takes `--project-root DIR --asset NAME`, plus `--expected-sha256` (and `--expected-layer-sha256` for `set`) to refuse the edit if someone else changed the art in the meantime. Writing a layered asset's master directly raises `LayeredAssetError`; `on_layers="flatten"` (MCP) explicitly drops the stack instead.

### Quality Checks (`lint --quality`, `lint --art-type`)

`mode8 lint --quality` and `mode8 verify --quality` add three craft checks on top of the contract lint. They report pixel coordinates but never change the pass result unless you add `--quality-strict` (exit `1` on warnings). Pick a subset with `--quality-rules`.

| Rule | Flags |
| :--- | :--- |
| `orphan_pixels` | Isolated single pixels with no same-color neighbor (noise from diffusion or stray strokes) |
| `jaggies` | Uneven staircase steps along the outer silhouette |
| `ramp_harmony` | Muddy or broken shading ramps among the colors used (or the given palette) |

`mode8 lint --art-type <type>` (MCP `art_type`) applies the measured quality-bar rules that `gen` ranks its candidates with: `grid`, `orphan_ratio`, `color_budget`, `dither`, `key_residue`, `frame_border`, `double_outline`, `subject_fill`, `ground_shadow`, and more. Unlike the advisory checks, these fail the lint. `--dither-ok` allows an intended dither pattern.

Contact sheets from `gen`, `inpaint`, `anim`, and `fx` (`--sheet`) wrap into grouped rows of at most 1600 px; set the column count with `--sheet-cols N` (default 12). A failed `gen` candidate is labelled with the first rule it failed. Labels use the built-in 5×9 pixel font.

### Ship Anywhere: Engine Exports (`mode8 export --formats`)

Every engine format packs the atlas once (`<name>_atlas.png` + `<name>_atlas.json` are always written alongside) and shares one feet pivot with the Godot scene: the pivot of the `idle` frame, else `--master`, else the first frame. Frames are top-left aligned, so the pivot is the same pixel in every frame; engines that need a normalized anchor (PixiJS, Unity) clamp it into each frame and list the frames that needed it under `pivot_clamped` in the report.

```bash
mode8 export assets/hero --out-dir exports/web --name hero \
  --formats pixi,phaser,love2d,css,indexed --palette nes_crimson_hero
mode8 export assets/hero --out-dir exports/unity --name hero \
  --formats unity --pixels-per-unit 16 --guid-namespace my-game
```

| Format | Writes | Stability |
| :--- | :--- | :---: |
| `godot`, `godot_scene` | `<name>.tres` `SpriteFrames`, `<name>.tscn` playable scene | stable |
| `pixi` | `<name>_pixi.json` (PixiJS v8 Spritesheet: frames with `anchor`, `animations`, fps / loop under `meta.mode8`) | stable |
| `phaser` | `<name>_phaser_atlas.json` (the JSON-hash atlas plus a per-frame feet `anchor`, which Phaser applies as each frame's custom pivot) + `<name>_phaser_anims.json` (Phaser 3 Animation Manager JSON; keys `<name>_<animation>`) | stable |
| `love2d` | `<name>.lua` (a Lua table of frame rects, pivot, and animations) | stable |
| `css` | `<name>.css` + `<name>_demo.html` (script-free sprite classes and `steps()` keyframes) | stable |
| `indexed` | `<name>_indexed.png` (palette PNG, index 0 transparent) + `<name>.hex` | stable |
| `unity` | `<name>_atlas.png.meta` (`TextureImporter`, Sprite Multiple, point filtering) | **experimental** |

Stable formats change layout only with a [`CHANGELOG.md`](https://github.com/danexpo/mode8/blob/main/CHANGELOG.md) entry; the experimental `unity` layout may still change, because Unity's importer schema varies between versions. The PixiJS and Phaser exports are checked against the real, pinned engines by `tests/conformance/` (see [Engine Conformance Tests](#engine-conformance-tests)).

**Godot 4** — copy the export folder anywhere in the project (the paths inside are relative), e.g. `res://art/hero/`:
```gdscript
$AnimatedSprite2D.sprite_frames = load("res://art/hero/hero.tres")
$AnimatedSprite2D.play("walk")
# or instance the playable scene from --formats godot_scene:
add_child(load("res://art/hero/hero.tscn").instantiate())
```

**PixiJS v8** — each texture's `defaultAnchor` is the feet pivot:
```js
import { AnimatedSprite, Assets, TextureStyle } from "pixi.js";
TextureStyle.defaultOptions.scaleMode = "nearest";           // crisp pixels
const sheet = await Assets.load("hero_pixi.json");
const walk = new AnimatedSprite(sheet.animations.walk);
const meta = sheet.data.meta.mode8.animations.walk;
walk.animationSpeed = meta.fps / 60;
walk.loop = meta.loop;
walk.play();
app.stage.addChild(walk);
```

**Phaser 3** — the texture key must be the export name (the animations reference it):
```js
// new Phaser.Game({ pixelArt: true, ... })
preload() {
  this.load.atlas("hero", "hero_atlas.png", "hero_phaser_atlas.json");  // per-frame feet anchor -> sprite origin
  this.load.animation("hero_anims", "hero_phaser_anims.json");  // registers hero_idle, hero_walk, ...
}
create() {
  this.add.sprite(160, 120, "hero").play("hero_walk");
}
```

**LÖVE** — draw with the pivot as the origin so the feet land on `(x, y)`:
```lua
local sheet = love.filesystem.load("hero.lua")()
local image = love.graphics.newImage(sheet.image)
image:setFilter("nearest", "nearest")
local quads = {}
for name, f in pairs(sheet.frames) do
  quads[name] = love.graphics.newQuad(f.x, f.y, f.w, f.h, image:getDimensions())
end
local walk = sheet.animations.walk            -- { frames = {...}, fps = 8, loop = true }
love.graphics.draw(image, quads[walk.frames[1]], x, y, 0, 1, 1, sheet.pivot.x, sheet.pivot.y)
```

**CSS** — no script needed; open `hero_demo.html` to see every frame and animation:
```html
<link rel="stylesheet" href="hero.css">
<div class="m8-hero m8-hero--idle"></div>        <!-- one static frame -->
<div class="m8-hero m8-hero--anim-walk"></div>   <!-- a playing animation -->
```

**Indexed palette PNG** — `<name>_indexed.png` is a mode `P` PNG whose index 0 is transparent and whose remaining entries are the `--palette` colors in order (plus pure black when the atlas uses it as the outline and the palette lacks it); `<name>.hex` lists the same opaque colors, one `rrggbb` per line, for palette-swap shaders, retro engines, and pixel editors. A semi-transparent pixel or an off-palette color fails the export before anything is written.

**Unity (experimental)** — put `hero_atlas.png` and `hero_atlas.png.meta` together in `Assets/` (Unity 2021 LTS, 2022 LTS, or Unity 6): the atlas imports as a Sprite (2D and UI) in Multiple mode with point filtering and no compression, one sprite per frame with a custom bottom-left pivot. `--pixels-per-unit` (default 16) sets the sprite scale, and the GUIDs are derived from the export name, so re-exporting keeps prefab and animation references; pass `--guid-namespace` (e.g. the project name) when two projects export the same name into one Unity project.

Export names must be plain file stems for every format (no path separators, `..`, a leading `.`, or `<>:"|?*`); a bad name, option, or palette fails before any file is written.

### 9-Slice UI Kits (`mode8 ui`)

`mode8 ui` draws palette-locked, deterministic UI pieces that stretch cleanly as 9-slice panels, colored from the palette's named material ramps (`--materials body=stone,accent=gold,bar=foliage` overrides them; `mode8 list materials` lists the names).

```bash
mode8 ui --kinds all --palette nes_master_gothic --style bevel --out-dir exports/ui
mode8 ui --kinds dialog_box,button --palette cyberpunk_neon --style scifi --out-dir exports/hud \
  --name hud --sheet exports/hud/hud_sheet.png
# Re-export a piece you hand-edited, with its 9-slice margins (left, top, right, bottom)
mode8 ui --kinds panel --source exports/ui/ui_panel.png --margins 4,4,4,4 --out-dir exports/ui_edit
```

| Kind | Pieces |
| :--- | :--- |
| `dialog_box`, `panel`, `slot_frame` | One piece each |
| `button` | `button_normal`, `button_hover`, `button_pressed`, `button_disabled` |
| `health_bar` | `health_bar_frame`, `health_bar_fill` |

Styles: `bevel` (default), `flat`, `rounded`, `scifi`. `--formats png,json,godot` (default: all three) writes:
- `<name>_<piece>.png` for every piece.
- A `<name>_ui.json` manifest: size, 9-slice margins, content insets, and minimum size per piece.
- One Godot `<name>_<piece>_stylebox.tres` (`StyleBoxTexture`, stretched and nearest-filtered) per piece, plus `<name>_button_focus_stylebox.tres` and a themed `<name>_health_bar.tscn`.
- `<name>_theme.tres`, a Godot `Theme` that styles `Panel`, `PanelContainer`, `PopupPanel`, `AcceptDialog`, `Button` (all four states), and `ProgressBar`, plus the `DialogBox` and `SlotFrame` type variations of `PanelContainer`. The theme uses the built-in pixel font (`<name>_font.png` / `.fnt`) at 1:1; `--font none` leaves it out, and `--font PATH.fnt` uses your own. `--size WxH` overrides every requested kind's size. `--source PNG --margins L,T,R,B` re-exports one hand-edited piece (name it in `--kinds`, e.g. `panel` or `button_hover`); `--size` and `--style` are rejected with `--source`, because a re-export keeps the PNG's own size and look.

```gdscript
# exports/ui copied to res://ui (any folder works: the paths inside are relative)
theme = load("res://ui/ui_theme.tres")
$Dialog.theme_type_variation = &"DialogBox"   # a PanelContainer
```

### Bitmap Pixel Font (`mode8 font`)

`mode8 font --out-dir DIR` exports the built-in 5×9 pixel font (7 px caps, 2 px descenders, proportional with tabular digits; `--mono` for fixed width; 95 printable ASCII glyphs) as an AngelCode BMFont text `<name>.fnt`, its `<name>.png` atlas, and `<name>_font.json` metrics. `--color`, `--outline`, and `--shadow` take `#rrggbb`; `--scale` (1–16) scales the glyphs and every effect; `--name` (default `font`) is also the font's face name. The report's `size` is the Godot font size that draws it 1:1. Output is byte-deterministic.

```bash
mode8 font --out-dir exports/font --name pixel --color '#f8f8f8' --outline '#000000' --scale 2
```

Godot 4 imports `.fnt` files as a `FontFile` (`label.add_theme_font_override("font", load("res://font/pixel.fnt"))`), PixiJS v8 loads them with `await Assets.load("pixel.fnt")` and `new BitmapText({ text, style: { fontFamily: "pixel" } })`, and LÖVE with `love.graphics.newFont("pixel.fnt")`.

### Genre Starter Projects (`mode8 init --template`)

`mode8 init DIR --template NAME` creates a project whose assets all come from Mode 8's deterministic CPU generators (no ComfyUI, identical PNGs on every run) on one palette, plus a Godot 4 project that plays them. Open it in `mode8 studio`, run it in Godot, export it, or repaint the hero with `mode8 gen`. `mode8 init --list-templates` prints the same list (`mode8 list templates` too).

```bash
mode8 init --list-templates
mode8 init my-game --template platformer
mode8 studio my-game
```

| Template | Palette · UI style · tiles | Assets |
| :--- | :--- | :--- |
| `platformer` | `nes_master_gothic` · `bevel` · 32×32 side view | `hero` (64×72 knight + frames), `slime`, `ground`, `wall`, `window`, `pillar`, `ledge`, `stairs`, `door`, `torch` (flicker frames), `chest`, `crate`, `coin`, `potion` |
| `topdown` | `snes_16bit_overworld` · `rounded` · 32×32 top-down | `hero` (48×48 + frames), `slime`, `grass`, `dirt`, `water`, `tree`, `signpost`, `chest`, `heart`, `coin`, `gem` |
| `isometric` | `isometric_terracotta` · `flat` · 40×20 isometric | `hero` (+ frames), `house`, `tower`, `floor`, `lawn`, `tree`, `chest`, `coin`, `potion` |
| `scifi` | `cyberpunk_neon` · `scifi` · 32×32 side view | `mech` (+ frames), `blob`, `starfighter`, `hull`, `wall`, `ledge`, `stairs`, `pillar`, `door`, `crate`, `energy_cell` |

Every template also adds one asset per UI kind (`ui_dialog_box`, `ui_panel`, `ui_button`, `ui_slot_frame`, `ui_health_bar`, with button states and health-bar frame / fill as frames), and copies the template palette to `palettes/`. Beside the assets it writes:
- `godot/`: a Godot 4 project with `main.tscn`, the hero on collidable terrain with props and a HUD; `player.gd`; the exported sprites, TileSet, UI kit with its theme, and bitmap font under `godot/art/`.
- `README.md`: how to run, check, and change the starter.
- `preview.png`: the scene at 2x, identical to Godot's render.

To play a starter, open it with `godot -e --path godot` (the editor imports the art on first open), or run `godot --headless --path godot --import` once and then `godot --path godot`. `mode8 verify --godot-project godot --render-scene res://main.tscn` renders it headless and checks the frame.

The characters keep their pose as `draft.png`, ready for `mode8 gen --draft`. Every asset is journaled as `create_asset` and passes lint against the template palette. Re-running never overwrites existing assets (they are reported as `skipped`) unless you pass `--force`. The report's `next` list gives the follow-up commands, relative to the project folder.

---

## Supported Open-Weight ComfyUI Models

Mode 8 uses overridable JSON ComfyUI API templates (`mode8/workflows/`) with zero custom nodes required:

| Preset | Backend Model | Purpose & Notes | Env Overrides |
| :--- | :--- | :--- | :--- |
| **`kleinedit`** *(recommended)* | FLUX.2 Klein 4B (`flux-2-klein-4b-fp8.safetensors`) + Qwen3-4B CLIP + FLUX.2 VAE | Best draft adherence, anatomy, masked inpainting, and optional `--ref` style locking (Apache-2.0, ~8–13 GB VRAM). | `MODE8_KLEIN_UNET`, `MODE8_KLEIN_CLIP`, `MODE8_KLEIN_VAE` |
| **`style`** | Z-Image-Turbo + Pixel Art LoRA | Text-to-image portraits, isometric assets, scenes & title screens, and icons; the render size is matched to `--size` (`--res` overrides it; `--midnight-sky`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_LORA` |

---

## Bundled Palettes, Drafts, Rigs & Tiles

**16 palettes** (pass by short name or path to any `--palette`; `mode8 list palettes` shows them). Every palette keeps `#000000` out of its interior colors, reserving it for the 1px outer outline, and declares named material ramps (`#ramp` lines: skin, metal, foliage, ...; `mode8 list materials`) that the procedural generators color from.

| Genre | Palette | Colors | Character |
| :--- | :--- | :---: | :--- |
| **16-Bit SNES** | `snes_16bit_overworld` | 32 | Sky/water, foliage, earth, gold, skin, and stone ramps for overworlds |
| **Cozy Pastel** | `cozy_pastel_rpg` | 24 | Soft pastels for farming / life-sim characters, tiles, and props |
| **Cyberpunk Neon** | `cyberpunk_neon` | 24 | Deep indigo shadows, neon magenta/cyan/lime glows, chrome greys |
| **Game Boy DMG** | `gameboy_dmg` | 4 | Classic four-shade green handheld ramp |
| **1-Bit Monochrome** | `monochrome_1bit` | 2 | Near-black ink on warm paper |
| **Vibrant 16** | `vibrant_16` | 16 | General-purpose saturated primaries, greys, and a warm brown |
| **Cutscene Painterly 48** | `cutscene_painterly_48` | 48 | Portraits, cutscenes, and illustrated backdrops |
| **Isometric Terracotta** | `isometric_terracotta` | 24 | Sun-baked clay, brick, teal tile, and olive for 2:1 isometric buildings |
| **Classic NES Gothic** | `nes_crimson_hero` (10), `nes_cobalt_brick` (8), `nes_ember_beast` (8), `nes_bone_knight` (8), `nes_flame_prop` (8), `nes_gilded_boss` (10), `nes_master_gothic` (32), `nes_midnight_bg` (7) | 7–32 | Dark 8-bit heroes, beasts, bosses, bricks, props, and night skies |

**20 archetype drafts** (`mode8 draft <name>`; shaded pose blockouts lit from the top left: side-view humanoids 64×72, the wolf `quadruped` 80×56, `boss_quadruped` 144×144; `--size` draws any size, including 1.0's; `mode8 draft --source IMAGE --size WxH` makes one from a concept render):
- *Side-view:* `adventurer_right`, `adventurer_left`, `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `slime`, `shrine`
- *Top-down, portrait & isometric:* `topdown_hero`, `portrait_bust`, `isometric_block`, `isometric_tower`
- *Sci-fi:* `mech_right`, `mech_left`, `starfighter`

**7 animation rigs** (`mode8 anim --rig <name>`, or your own `--rig-file`): `humanoid`, `quadruped`, `boss_quadruped`, `flyer`, `topdown` (idle / walk / attack / hurt), `mech` (idle / walk / fire / hurt), `vehicle` (idle / thrust / bank).

**37 deterministic tile kinds** (`mode8 tile <kind>`; terrain is drawn natively at its `--size` and `--variants N` writes mutually seamless variants):
- *Terrain (top-down):* `grass`, `dirt`, `water`, `cobble`, `scifi_panel`, `iso_tile`
- *Side view (platformers):* `ground_top`, `ground_fill`, `wall_back`, `ledge`, `pillar`, `stair_step`, `window_arch`, `door`
- *Structures:* `brick`, `platform`, `stair_up`, `stair_down`, `gate`
- *Props:* `sconce`, `torch`, `signpost`, `crate`, `chest`, `tree`
- *Weapons & pickups:* `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `coin`, `energy_cell`
- *UI:* `hud_portrait`

---

## Drop-In Coding Agent Skill

Mode 8 ships with a ready-to-use [`SKILL.md`](https://github.com/danexpo/mode8/blob/main/SKILL.md) for **Claude Code**, **T3 Code**, **Pi**, and **Codex**:

```bash
mkdir -p ~/.claude/skills/mode8
cp SKILL.md ~/.claude/skills/mode8/SKILL.md
```

---

## What's Included

```text
mode8/
├── mode8/                  # Core Python package, CLI, MCP server & Studio GUI (AGPL-3.0-only)
│   ├── cli.py              # The CLI (27 subcommands, incl. `mode8 schema` and `mode8 list`): JSON when piped, a summary on a terminal
│   ├── humanize.py         # Human summaries, progress and errors for the terminal
│   ├── project.py          # File-backed mode8.toml project, transactional layer stacks, undo journal & sparse overrides
│   ├── drafts.py           # 20 shaded archetype pose blockouts (side-view, top-down, portrait, isometric, sci-fi) + drafts from concept renders
│   ├── gen.py              # Portable ComfyUI client: art-type profiles, repaint prompts, one-at-a-time candidates, quality gates & seed reproducibility
│   ├── inpaint.py          # Masked region regeneration (pinned-pixel safe) & style-locked cast batching
│   ├── doctor.py           # ComfyUI health/model checker (`doctor`) & Apache-2.0 model bootstrapper (`setup`)
│   ├── anim.py             # 7 zero-boiling pixel-locked rigs + custom JSON `--rig-file` support
│   ├── parts.py            # Indexed `parts.png` label-map animation, draft auto-rigging & pixel pinning
│   ├── tile.py             # 37 palette-locked deterministic terrain (top-down & side view), props, weapons, pickups & HUD portraits
│   ├── autotile.py         # 16/47-tile blob autotiles, seam lint, Godot TileSet.tres (with collision) & Tiled .tsx
│   ├── ramps.py            # Named material ramps (#ramp lines) every procedural generator colors from
│   ├── export.py           # Packed atlas PNG+JSON, Godot 4 SpriteFrames.tres, preview GIFs, .tscn scenes & lighting atlases
│   ├── engines/            # Engine writers: PixiJS, Phaser 3, LÖVE, CSS, indexed PNG, Unity .meta (experimental)
│   ├── ui.py               # Palette-locked 9-slice UI kits + Godot StyleBoxTexture / Theme export
│   ├── starters.py         # `mode8 init --template` genre starter projects with a runnable Godot 4 project
│   ├── godot_paths.py      # How exported .tres / .tscn files reference their PNGs (relative by default)
│   ├── godot_project.py    # Godot 4 project / TileSet writer and headless Godot runner
│   ├── importer.py         # Sprite sheet / frame folder / Aseprite import into project assets, with palette extraction
│   ├── boxes.py            # Feet pivots, hurtboxes, hitboxes, collision polygons & playable Godot 4 .tscn scenes
│   ├── maps.py             # Pixel-quantized normal maps, emission presets & masks, Godot 4 CanvasTexture & emission shader
│   ├── aseprite.py         # Pure-Python multi-layer Aseprite (.ase/.aseprite) binary reader & writer
│   ├── pixelize.py         # Grid-aware pixelization: pixel-grid detection, background keying + despill, OKLab clustering, auto palettes
│   ├── recolor.py          # Deterministic ramp-to-ramp palette-swap variants + Godot 4 palette-swap shader export
│   ├── fx.py               # 11 deterministic palette-locked VFX kinds (sprite-derived & standalone)
│   ├── lint.py             # Contract lint (alpha, palette, interior black, pose match, facing), measured quality-bar rules + --fix
│   ├── quality.py          # Advisory quality linter: orphan pixels, silhouette jaggies & ramp harmony
│   ├── sheet.py            # Multi-row auto-wrapping contact sheets
│   ├── font.py             # Built-in 5x9 proportional bitmap font for sheet labels & AngelCode BMFont export
│   ├── schema.py           # `mode8 schema`: the machine-readable v1 contract (+ contract.py renders docs/CONTRACT.md)
│   ├── limits.py           # Every documented size / count cap
│   ├── errors.py           # The v1 exception classes & the one error envelope
│   ├── verify.py           # Batch asset linter, animation stability check & headless xvfb Godot sprite-tracking gate
│   ├── mcp_server.py       # Stdio MCP server: 28 pipeline, project co-editing, layer, UI, font & starter tools, inline PNG previews
│   ├── studio/             # Local Starlette + WebSocket backend & zero-build Canvas2D pixel workbench UI (select, tiled, shade, palette editor, layers)
│   ├── workflows/          # Overridable ComfyUI API JSON workflow templates
│   ├── templates/godot4/   # Pure GDScript Godot 4 HUD, overlay & starter player templates (MIT; shipped in the wheel)
│   └── palettes/           # 16 bundled non-black-interior .gpl palettes with material ramps (MIT)
├── .github/workflows/      # GitHub Actions CI (Python 3.11–3.13, wheel packaging, Node JS tests, headless Godot 4, engine conformance)
├── SKILL.md                # Drop-in skill for Claude Code / T3 Code / Pi / Codex
├── CHANGELOG.md            # Release history
├── docs/CONTRACT.md        # The generated v1 stability contract
└── tests/                  # Offline unit, mocked-ComfyUI, MCP, Studio, layers, Node JS & headless-Chromium E2E tests
                            #   (tests/conformance/: pinned PixiJS + Phaser loading the exports, opt-in)
```

---

## Development & Tests

```bash
pip install -e ".[all,test]"
python -W error -m unittest discover -s tests
```

The suite is offline: ComfyUI is mocked, and the headless-Chromium Studio tests and the Godot 4 tests skip cleanly when no browser (`CHROMIUM_BIN`) or `godot` binary is installed.

### Engine Conformance Tests

`tests/conformance/` loads the `pixi` and `phaser` exports (and the `mode8 font` BMFont) in the real engines — PixiJS 8.23.0 and Phaser 3.90.0, pinned in `tests/conformance/package-lock.json` — inside headless Chromium, and checks frame rects, `defaultAnchor` pivots, animation frame lists, `frameRate`, and `repeat`. It is opt-in, needs Node.js and Chromium, and runs as its own CI job:

```bash
(cd tests/conformance && npm ci)
MODE8_CONFORMANCE=1 python -m unittest discover -s tests -p "test_engine_conformance.py" -v
```

---

## License

- **Mode 8 toolkit (`mode8/` except the two MIT folders below, `SKILL.md`):** Licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0-only)** — see [`LICENSE`](https://github.com/danexpo/mode8/blob/main/LICENSE). Anyone distributing modified versions or offering Mode 8 as a hosted/network service must share their source code under AGPLv3.
- **Generated assets:** Mode 8 claims **no copyright or license restrictions** over sprites, animations, tiles, or other artwork you generate with it (use them freely in commercial or non-commercial games; upstream recommended weights are Apache-2.0).
- **Godot templates and palettes (`mode8/templates/godot4/`, `mode8/palettes/`):** `mode8/templates/godot4/` and `mode8/palettes/` are MIT ([`mode8/templates/godot4/LICENSE`](https://github.com/danexpo/mode8/blob/main/mode8/templates/godot4/LICENSE), [`mode8/palettes/LICENSE`](https://github.com/danexpo/mode8/blob/main/mode8/palettes/LICENSE)), so you can drop the HUD, overlay and player scripts and the palettes straight into any commercial or proprietary game without copyleft obligations.
