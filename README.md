# Mode 8

> **The SNES PPU had Modes 0–7. Mode 8 is the offline, agent-first, multi-genre pixel-art studio & pipeline.**

Mode 8 is a lightweight, AGPLv3-licensed Python CLI, MCP server, and interactive pixel-editor studio for creating crisp, authentic pixel art in **any genre** — side-view sprites, top-down RPG characters, dialogue portraits, 2:1 isometric assets, widescreen cutscenes & title screens, inventory icons, and seamless tiles & textures — plus deterministic pixel-locked animations, palette-swap variants, palette-locked VFX frames, autotiles, Aseprite files, engine-ready atlases, playable Godot 4 scenes with hitboxes, 2D lighting maps, and HUD elements — and for importing the sprite sheets, frame folders, and `.aseprite` files you already have. Everything runs on **100% local open-weight models** (ComfyUI + Apache-2.0 FLUX.2 Klein 4B or Z-Image-Turbo), designed so **coding agents and human artists can edit the exact same art together** on disk.

![Mode 8 Live Godot 4 Demo: NES HUD, Armored Knight, Wolf, Slime, Stairs & Castle Backdrop](docs/images/showcase_demo.png)

---

## One Pipeline, Every Pixel Genre

![Mode 8 Multi-Genre Showcase: Widescreen Scene, Dialogue Portrait, 2:1 Isometric Cottage, Top-Down RPG Ranger, Cyberpunk Mech & Seamless Tile](docs/images/showcase_multigenre.png)

Pick an art type (`mode8 gen --art-type …`, or the **Art Type** selector and **Starter Presets** in `mode8 studio`) and Mode 8 supplies sensible defaults for the preset, size, background keying, outline, color metric, dithering, and tiling. Every default can be overridden with an explicit flag.

| Art Type | What It Makes | Default Size | Suggested Start (input · palette) |
| :--- | :--- | :---: | :--- |
| **`sprite`** | Side-view characters, enemies & bosses with zero-boiling animations | 32×36 | `adventurer_right` · `vibrant_16` |
| **`topdown`** | 3/4 top-down RPG heroes, NPCs & overworld objects | 32×32 | `topdown_hero` · `snes_16bit_overworld` |
| **`portrait`** | Dialogue portraits & character busts | 64×64 | text prompt (or `portrait_bust` + `kleinedit`) · `cutscene_painterly_48` |
| **`isometric`** | 2:1 isometric blocks, towers & buildings | 64×64 | text prompt (or `isometric_block` + `kleinedit`) · `isometric_terracotta` |
| **`scene`** | Widescreen cutscenes, backdrops & title screens | 320×180 | text prompt · `cutscene_painterly_48` |
| **`icon`** | Inventory & ability icons | 24×24 | text prompt · `vibrant_16` |
| **`tile`** | Seamless tiles & textures (wraps on X and Y) | 64×64 | text prompt · `snes_16bit_overworld` |

The dark 8-bit gothic look is still one palette away: the eight classic `nes_*` palettes ship alongside 16-bit, pastel, neon, handheld, 1-bit, painterly, and isometric sets (see [Bundled Palettes, Drafts, Rigs & Tiles](#bundled-palettes-drafts-rigs--tiles)).

---

## What's New in v0.8.0

- **Multi-layer sprite stacks & Aseprite layers** — an asset can carry up to 32 layers (visibility, opacity) while `master.png` stays the exact flattened result, and every layer edit is one undoable journal entry. Manage them with `mode8 layers list|add|set|remove|order|merge|flatten`, keep an Aseprite file's layers on import with `mode8 import --layers keep`, and write them back as real Aseprite layers with `mode8 aseprite export --project DIR --asset NAME --layers`.
- **Foliage-safe emission presets** — `--emissive auto|neon|flame|none`, exact `#rrggbb` colors, or unions such as `neon,#ffcc00`, with `--emissive-min-chroma`, `--emissive-min-lightness`, and `--emissive-exclude` to tune them. Bright greens stay unlit, and a warning flags emission maps covering more than 25% of the sprite.
- **Advisory pixel-art quality linter** — `mode8 lint --quality` / `mode8 verify --quality` flag orphan pixels, silhouette jaggies, and muddy palette ramps without failing the build (`--quality-strict` makes them fail, `--quality-rules` picks a subset).
- **Crisp 5×7 pixel font & multi-row contact sheets** — sheet labels use a built-in bitmap font with no system-font dependency, and sheets wrap into rows of at most 1600 px (`--sheet-cols N`).
- **Studio Layers panel & atomic Offset ½** — show / hide, rename, opacity, add, duplicate, delete, reorder, merge down, and flatten layers on the canvas. Offset ½ now shifts the master, every layer, the pins, and the part map as one transaction, so one `Ctrl+Z` undoes it.
- **23 subcommands, 25 MCP tools** — `mode8 layers` on the CLI and `mode8_project_layers`, `mode8_project_save_layer`, and `mode8_project_edit_layers` over MCP.

Earlier releases (import, Godot scenes, lighting maps, palette editor, adaptive chroma-key, recolor, VFX, MCP co-editing, and more) are listed in [`CHANGELOG.md`](CHANGELOG.md).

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
| **Wrong facing / chaotic scale** | Text-only prompts ignore pose, facing, perspective, and hitboxes. | **Draft-Guided Generation (`mode8 draft` → `mode8 gen`):** Start from a 1× archetype pose draft (side-view, top-down, portrait, isometric, mech, or ship) and verify silhouette IoU + mirrored-facing checks via `mode8 lint --draft`. |
| **Animation "boiling"** | Diffusing each walk/attack frame independently mutates faces, hoods, and colors every frame. | **Pixel-Locked Part Articulation (`mode8 anim` / `mode8 parts`):** Diffuse *one* approved master sprite, then articulate proportional bands or painted part-label maps (`parts.png` + `rig.json`) with sparse non-destructive per-frame hand-edit overrides. |
| **Magenta halos & muddy blacks** | Quantizing palettes before keying alpha snaps backgrounds into sprites; `#000000` interiors melt into dark skies. | **Pre-Quantization Keying + Non-Black Interiors:** Alpha keying runs *before* redmean/OKLab palette snapping (with optional Bayer/checker dithering), interior palettes ban `#000000`, and `--outline` adds a crisp 1px outer outline that reads on any backdrop (`--bg opaque` keeps scenes, portraits, and tiles un-keyed). |
| **Noisy tiny tiles & UI** | Diffusion struggles on 8px–16px bricks, grass, stairs, weapons, and pickups. | **Deterministic Tile/Autotile/Export Kit (`mode8 tile`, `autotile`, `export`, `aseprite`):** Palette-locked tiles, 16/47-tile blob autotiles, packed atlases, Godot 4 `SpriteFrames.tres` / `TileSet.tres`, Tiled `.tsx`, `.aseprite`, GIFs, and a drop-in 8-bit HUD. Diffused textures wrap seamlessly with `--tile-x` / `--tile-y`. |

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
- One-click **Starter Presets** in the New Asset dialog — `Sprite`, `Top-Down`, `Portrait`, `Isometric`, `Scene / Title`, `Icon`, `Tile` — that fill in the canvas size, archetype draft, and palette (all still freely editable)
- An **Art Type** selector in the AI pane that applies the recommended preset, outline, and **Quantize & Tiling** defaults (color metric, dither, `Tile X` / `Tile Y`) for each kind of art
- Canvases from 16×16 icons up to 480×270 title screens that auto-fit the stage on desktop, tablet, and phone
- Integer-zoom nearest-neighbor Canvas2D editor with indexed palette locking (`B` pencil, `E` eraser, `L` line, `R` rect, `G` fill, `I` eyedropper, `M` mask repaint brush, `P` provenance pin brush, `D` Bayer dither, `X` mirror-X)
- **Marquee Select & transform (`Q`)** — drag a box, drag inside it to lift and move the pixels, nudge with the arrow keys (`Shift` = 8px), `Ctrl/Cmd+C` / `X` / `V` through a clipboard that survives frame and asset switches, `Shift+H` / `Shift+V` to flip, `Delete` to clear, `Enter` (or a click outside) to commit as one undo step, `Esc` to cancel. On touch screens the same actions appear as `Copy` / `Paste` / `Flip H` / `Flip V` / `Clear` / `Done` buttons above the canvas
- **3×3 Tiled Canvas (`T`)** — a wrap preview that switches on automatically for `tile` assets: paint on any of the nine copies, strokes that leave one edge continue from the opposite one, and `Offset ½` (plus 1px wrap-shift arrows) moves the seams to the middle where they are easy to fix — master, layers, pins, and parts shift together as one undo step
- **Live Palette Editor & Ramp Builder** — `Edit` in the Palette panel opens the selected palette as a working copy: click a chip to recolor it with the color picker or a hex field, reorder with `←` / `→`, remove with `×`, add the primary ink with `+ Primary`, and grow a 4-step hue-shifted shading ramp around any color with `+ Ramp` (shadows drift cooler, highlights warmer). `Save` writes a project palette to `palettes/<name>.gpl` — a bundled palette is saved as `<name>_custom`, never overwritten — and `Save & Apply` also remaps the open asset onto it. `#000000` stays reserved for the 1px outer outline
- **Palette `.gpl` / `.hex` import** — `Import` (or dropping a file onto the Palette panel) adds a GIMP `.gpl` or a `.hex` color list to the project and selects it; pure black entries are dropped and reported
- **Live Swap Preview** — tick `Preview` beside the palette selector to see the chosen palette (or the palette being edited) remapped onto the canvas and the 1× preview with the selected metric and Bayer setting. Nothing is written until `Swap`: unticking, painting, or switching assets returns to the real pixels, and the undo history is untouched
- **Shading & clean-line kit** — a `Perfect` toggle for pixel-perfect 1px strokes (no doubled corner pixels on diagonals and curves), a ramp-aware **Shade brush (`U`)** that steps each touched pixel one palette-ramp step darker per stroke (right-drag, or the `Lighten` toggle on touch, goes lighter) without ever leaving the locked palette, and a palette **Replace** button that recolors every secondary-ink pixel on the layer to the primary ink in one undo step
- `Master`, `Draft`, `Parts` (painted rig label map), `Pins` (hand-painted pixels preserved across AI regen), and non-destructive `Frame` override layers
- A **Layers panel** for multi-layer assets — eye toggle, double-click rename, opacity slider, and add / duplicate / delete / move up / move down / merge down / flatten — composited live on the canvas, with a confirmation before any edit that would flatten the stack
- Live lint squiggles + IoU meter (plus an optional `Quality checks` toggle for orphans, jaggies, and ramps) + 1× in-context preview + onion-skin timeline, on four backdrops cycled with `K` (midnight sky, transparency checker, charcoal, light)
- Local ComfyUI generation & masked region "Repaint This" candidate tray (works 100% offline as a pixel editor even with no GPU/ComfyUI)
- AI workbench controls for a **Style Reference** asset (`kleinedit`), **Auto Colors** (4–48 color auto-palette instead of the locked palette), and **Background** handling (auto / key corners / keep opaque), plus **Candidate Compare**: tap a candidate to pin it over the canvas, drag the wipe divider between candidate and current master, hold `\` to flash the master, and read each candidate's changed-pixel count (`Δ N px`)
- An **Export** pane with one-click `Atlas`, `Godot`, and `GIF` output, plus opt-in `Aseprite` (`.aseprite`, and `<name>_layers.aseprite` for layered assets), `Godot Scene` (`.tscn` + hitboxes), `Normal Map`, and `Emission Map` checkboxes with an emission preset selector (Godot resources reference `res://assets/`)
- Responsive drawers, touch painting, and pinch-to-zoom on tablets and phones
- Live file-watch sync (`watchfiles` + WebSockets) with content-addressed undo/redo so humans and AI coding agents co-edit the same project safely

### Connect Coding Agents via MCP (`mode8 mcp`)
```bash
mode8 mcp
```
Runs a stdio MCP server exposing 25 Mode 8 tools directly over the in-memory Python engine — returning structured JSON **plus inline PNG `ImageContent` previews** so vision-capable coding agents inspect drafts, contact sheets, animation strips, and atlases natively.

| MCP Tools | Purpose |
| :--- | :--- |
| `mode8_draft`, `mode8_gen`, `mode8_anim`, `mode8_tile`, `mode8_export`, `mode8_lint`, `mode8_pixelize`, `mode8_doctor`, `mode8_verify` | The file-based pipeline: draft → generate → lint → animate → export → verify. `mode8_lint` / `mode8_verify` take `quality` / `quality_rules`; `mode8_anim` / `mode8_fx` take `sheet_cols`. |
| `mode8_check_animation` | Deterministic animation stability report: per-frame bounding box, foot-plant drift, center drift, and size jitter against the idle frame, with exact re-plant offsets. |
| `mode8_recolor`, `mode8_fx` | Palette-swap variants (and the Godot palette-swap shader) and palette-locked VFX frame strips. |
| `mode8_import`, `mode8_maps` | Import a sprite sheet, frame folder, or Aseprite file as a project asset; build normal maps and emission masks for sprite frames. `mode8_export` also takes the `godot_scene`, `normal`, and `emission` formats. |
| `mode8_project_info`, `mode8_project_get_asset` | Open a `mode8.toml` project and read an asset exactly as the Studio sees it (size, palette, art type, master SHA-256, frames, overrides, undo state). |
| `mode8_project_create_asset`, `mode8_project_save_master`, `mode8_project_save_override` | Journaled `agent` edits to the same files the Studio edits. Pass `expected_sha256` so a concurrent human edit raises a conflict instead of being overwritten; `respect_pins` keeps hand-pinned pixels. |
| `mode8_project_layers`, `mode8_project_save_layer`, `mode8_project_edit_layers` | Read a layer stack (per-layer SHA-256 and previews), paint or add one layer, and init / set / reorder / delete / duplicate / merge down / flatten. `mode8_project_save_master` refuses layered assets unless `on_layers="flatten"`. |
| `mode8_project_history`, `mode8_project_undo`, `mode8_project_redo` | The shared operation journal across human, agent, and CLI edits — every write is reversible. |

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
  --size 32x36 --n 3 --outline \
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

# 5b. Playable Godot 4 scene (pivot, hurtboxes, attack hitboxes) + normal & emission maps
mode8 export assets/hero --out-dir exports --name hero \
  --format atlas,godot,gif,godot_scene,normal,emission \
  --parts parts/hero_parts.png --master assets/hero.png --facing right
mode8 maps assets/hero.png --out-dir exports/hero_maps --parts parts/hero_parts.png

# 6. Deterministic palette-swap variants + a Godot 4 palette-swap shader (CPU, no diffusion)
mode8 recolor assets/hero --out-dir exports/hero_bone --to nes_bone_knight
mode8 recolor assets/hero --out-dir exports/hero_swap --name hero --shader \
  --variants bone=nes_bone_knight,ember=nes_ember_beast

# 7. Deterministic palette-locked VFX frames (sprite-derived & standalone)
mode8 fx --kinds hitflash,dissolve,afterimage --src assets/hero.png --palette nes_crimson_hero \
  --out-dir assets/hero_fx --prefix hero --sheet shots/hero_fx.png
mode8 fx --kinds explosion,sparkle,slash_arc --palette nes_flame_prop --size 32x32 \
  --frames 6 --seed 7 --out-dir assets/fx

# 8. Deterministic tiles, 16/47-tile blob autotiles, Godot TileSet & Tiled TSX
mode8 tile sword --palette nes_master_gothic --out assets/sword.png
mode8 autotile brick --palette nes_cobalt_brick --layout blob47 --out-dir exports/terrain

# 9. Style-locked multi-character cast batching
mode8 cast cast.json --out-dir exports/cast --dry-run

# 9b. Import art you already have into the project (sheet, frame folder, or .aseprite)
mode8 import sheets/slime_strip.png --project . --name slime --cell-size 16x16
mode8 import art/wolf.aseprite --project . --name wolf

# 9c. Layer stacks: keep Aseprite layers on import, edit layers, export them back
mode8 import art/wolf.aseprite --project . --name wolf_layered --layers keep
mode8 layers add --project . --asset wolf_layered --image art/scar.png --name Scar
mode8 aseprite export --project . --asset wolf_layered --layers --out exports/wolf_layers.aseprite

# 10. Lint, advisory quality checks, auto-fix & live-engine verification
mode8 lint assets/hero.png --size 32x36 --draft drafts/hero.png --palette nes_crimson_hero --check-interior-black
mode8 lint assets/hero.png --palette nes_crimson_hero --quality
mode8 lint assets/hero.png --palette nes_crimson_hero --fix
mode8 verify --assets-dir assets --palette nes_master_gothic
mode8 verify --assets-dir assets/hero --palette nes_crimson_hero --check-anim
```

Every subcommand emits machine-readable JSON on stdout with stable exit codes: `0` pass, `1` lint/check failure, `2` CLI usage error, `3` runtime/backend error.

### Any Genre in One Command (`mode8 gen --art-type`)
```bash
# Top-down RPG hero: draft-guided, 16-bit overworld palette
mode8 draft topdown_hero --palette snes_16bit_overworld --out drafts/hero_td.png
mode8 gen "16-bit top-down RPG hero, green tunic, brown boots" \
  --art-type topdown --draft drafts/hero_td.png --palette snes_16bit_overworld --out assets/hero_td.png

# Dialogue portrait (64x64, OKLab matching + Bayer dithering by default)
mode8 gen "smiling innkeeper, warm candlelight" \
  --art-type portrait --palette cutscene_painterly_48 --out assets/innkeeper_portrait.png

# 2:1 isometric building
mode8 gen "small cottage with a terracotta roof" \
  --art-type isometric --palette isometric_terracotta --out assets/cottage_iso.png

# Widescreen title screen with an auto-palette (no .gpl needed)
mode8 gen "ancient lighthouse on a cliff at sunset" \
  --art-type scene --size 480x270 --colors 32 --out assets/title_screen.png

# Inventory icon
mode8 gen "blue mana potion in a round flask" \
  --art-type icon --palette vibrant_16 --out assets/icon_potion.png

# Seamless texture that wraps on both axes
mode8 gen "mossy cobblestone floor" \
  --art-type tile --palette snes_16bit_overworld --tile-x --tile-y --out assets/cobble_floor.png
```

| `mode8 gen` Flag | Values | Effect |
| :--- | :--- | :--- |
| `--art-type` | `sprite`, `portrait`, `isometric`, `topdown`, `scene`, `icon`, `tile` | Asset-type profile supplying the preset, size, background, outline, metric, dither, and tiling defaults. Explicit flags always win. |
| `--colors N` | positive integer | Auto-palette: quantize to `N` colors derived from the image itself when no `--palette` is given — no `.gpl` required. |
| `--metric` | `oklab`, `redmean` | Nearest-color metric used when snapping to the palette (`oklab` is perceptual; `redmean` is the fast classic). |
| `--dither` | `none`, `bayer4`, `bayer2`, `checker` | Ordered dithering applied during quantization. |
| `--tile-x`, `--no-tile-x`, `--tile-y`, `--no-tile-y` | — | Enable or disable seamless horizontal and/or vertical wrapping (useful for single-axis scrolling parallax or overriding `--art-type tile`). |
| `--bg` | `corners`, `none`, `opaque` | `corners` keys the flat corner background to alpha; `none` uses the preset default; `opaque` never keys (scenes, portraits, tiles). |
| `--outline`, `--no-outline` | — | Force or disable the 1px `#000000` outer outline, whatever the art type's default (`--outline-black` remains as an alias). |
| `--key` | `auto` *(default)*, `magenta`, `green`, `cyan`, `blue`, `yellow`, `orange`, `#rrggbb` | Chroma-key background color. `auto` picks the candidate furthest (OKLab) from every palette color, so the key never collides with the sprite's own colors. |
| `--no-despill` | — | Keep key-blended edge pixels. By default the 1px silhouette fringe tinted by the key color is removed (or restored to its interior color) before palette snapping. |

### Palette-Swap Variants (`mode8 recolor`)

`mode8 recolor` remaps sprites color-for-color onto another palette — ramp to ramp, keeping each color's relative lightness — so variants stay pixel-identical in shape and need no regeneration. Inputs are PNG files or directories of frames.

| `mode8 recolor` Flag | Effect |
| :--- | :--- |
| `--to PALETTE` | Target palette (bundled name or `.gpl` path). Writes the recolored PNGs to `--out-dir`. |
| `--from PALETTE` | Source palette (default: the sprites' own opaque non-black colors). |
| `--map MAP.json` | Explicit color map `{"#rrggbb": "#rrggbb"}` instead of (or on top of) the automatic ramp mapping. |
| `--shader` | Also write `<name>_palettes.png` (lookup texture), `<name>_palette_swap.gdshader`, and `<name>_palette_swap.tres` (`ShaderMaterial`) for Godot 4; set the material's `variant_index` to switch palettes at runtime. |
| `--variants name=palette[,...]` | Named palettes baked into the shader lookup texture (default: the `--to` palette). |
| `--name`, `--godot-res-prefix` | Base name of the shader exports and the `res://` folder they will live in. |

### Deterministic VFX Frames (`mode8 fx`)

`mode8 fx --kinds <a,b,...> --out-dir <dir>` writes `<prefix>_<kind>_NN.png` frames (just `<kind>_NN.png` without `--prefix`) with binary alpha and no off-palette colors, so they pass `mode8 lint` against the same palette and export like any other frame directory.

| Kind | Needs `--src` | Effect |
| :--- | :---: | :--- |
| `hitflash`, `dissolve`, `spawn`, `shatter`, `afterimage`, `outline_pulse` | yes | Derived from a master sprite and reusing only its colors (plus `--palette` when given). |
| `impact`, `slash_arc`, `explosion`, `smoke_puff`, `sparkle` | no | Drawn from scratch on a `--size WxH` canvas, palette-mapped with a crisp 1px outline. |

Shared flags: `--frames N` (default 6), `--seed N` for reproducible variation, `--prefix`, and `--sheet` for a zoomed contact sheet.

### Import Existing Art (`mode8 import`)

`mode8 import <src> --name <asset>` turns art made elsewhere into a project asset (`assets/<name>/` with a master, frames, and an animation map), ready for the Studio, per-frame overrides, and every export format. The project (`--project`, default `.`) is initialized if needed.

| Source | How It Is Read |
| :--- | :--- |
| `.ase` / `.aseprite` | Composited frames; tags become animations, and each tag's fps comes from its frame durations. |
| Folder of PNG frames | Natural-sorted; the shared `<prefix>_` is stripped (`hero_walk_0.png` → `walk_0`) and animations are inferred from the frame names. |
| PNG sprite sheet or strip | Cut into cells by `--cell-size WxH` or a `--cols` × `--rows` grid (square strips are detected automatically), honoring `--margin` and `--spacing`; fully transparent cells are skipped unless `--keep-empty`. |

Other flags: `--frame-names a,b,c` (one per imported frame), `--master-frame` (default `idle`, else the first frame), `--fps` for PNG sources, `--art-type`, and `--palette` to lock an existing bundled or project palette. Without `--palette`, a `.gpl` is extracted from the imported pixels into the project's `palettes/` folder. Pure black (`#000000`) is left out of that extracted `.gpl` — it stays reserved for the 1px outer outline — while the black pixels in the imported art itself are untouched.

### Gameplay Boxes, Godot 4 Scenes & 2D Lighting (`mode8 export`, `mode8 maps`)

`mode8 export --format` accepts three opt-in formats next to the default `atlas,godot,gif`:

| Format | Writes | Notes |
| :--- | :--- | :--- |
| `godot_scene` | `<name>.tscn` (plus the atlas and `SpriteFrames.tres` it instances) | `CharacterBody2D` + `AnimatedSprite2D` on one shared feet pivot (no foot sliding between animations), a body `CollisionShape2D`, and a `Hitbox` `Area2D` enabled by an `AnimationPlayer` only on active attack frames (`attack`, `fire`, `cast`, `flare`, `slash`, `strike` — never `windup`). With `atlas` in the same export, the pivot and per-frame hurtboxes / hitboxes are also embedded in the atlas JSON. |
| `normal` | `<name>_atlas_n.png`, `<name>_lit.tres` | Normal-map atlas bevelled from each silhouette and quantized into a few light directions so `Light2D` shading stays crisp, plus a `CanvasTexture` pairing it with the diffuse atlas (nearest filtering). |
| `emission` | `<name>_atlas_e.png`, `<name>_emission.gdshader`, `<name>_emission.tres` | Emission mask of the glowing pixels, with an additive `canvas_item` shader and a ready `ShaderMaterial`. |

Tuning flags: `--parts PARTS.png` (with `--master`) derives hurtboxes from body parts and hitboxes from weapon parts and bevels each part separately; `--facing left|right` places the strike box when there is no part map; `--bevel` (default 2.5 px), `--strength` (2.0), and `--levels` (8) shape the normals; `--emissive` selects what glows (next section).

**Where the files go in Godot:** the `godot`, `godot_scene`, `normal`, and `emission` formats write `.tres` / `.tscn` resources that point at their textures by `res://` path. `mode8 export --godot-res-prefix` sets the folder those paths use (default `res://assets`), so copy the export into that folder of your Godot project — or pass, say, `--godot-res-prefix res://art/hero` to match where the files will actually live. Exports from the Studio's Export pane use the default `res://assets`.

`mode8 maps <png-or-dir>... --out-dir DIR` writes the same maps per sprite instead of per atlas — `<stem>_n.png` and `<stem>_e.png` — with the same `--parts`, `--bevel`, `--strength`, `--levels`, and `--emissive` flags, for engines other than Godot or for custom packing.

### Emission Presets (`--emissive`)

| Value | What Glows |
| :--- | :--- |
| `auto` *(default)* | Bright, saturated accents (gems, neon, flames) — foliage-safe, so grass and leaves stay unlit |
| `neon` | Cool neon and magic hues (cyan, blue, violet, magenta) |
| `flame` | Warm fire, embers, and gold |
| `none` | Nothing (must stand alone) |
| `#rrggbb,...` | Exactly these colors; combine with presets, e.g. `neon,#ffcc00` |

Presets only light pixels above `--emissive-min-chroma` (OKLab chroma, default 0.13) and `--emissive-min-lightness` (0–1, default 0.58); `--emissive-exclude '#rrggbb,...'` keeps colors such as bright skin or UI dark. Reports include `emissive_coverage`, and an `emission_coverage_high` warning appears when more than 25% of the opaque pixels glow. The same flags work on `mode8 export` and `mode8 maps` (and as `emissive`, `emissive_min_chroma`, `emissive_min_lightness`, `emissive_exclude` over MCP).

### Layer Stacks (`mode8 layers`)

Any project asset can become a stack of up to 32 layers stored in `assets/<name>/layers/`. `master.png` is always the flattened stack, so every export, lint, and animation step keeps working unchanged, and each layer operation is one undoable journal entry shared with the Studio and MCP.

| Command | Effect |
| :--- | :--- |
| `mode8 layers list` | Print the stack (bottom → top) with per-layer SHA-256 and the master SHA-256. |
| `mode8 layers add [--image PNG] [--name] [--opacity] [--hidden] [--above ID \| --below ID]` | Add a layer (blank unless `--image`); a flat asset becomes a stack first. |
| `mode8 layers set --layer ID [--image PNG] [--name] [--opacity] [--visible \| --hidden]` | Change a layer's pixels or properties. |
| `mode8 layers remove --layer ID` / `merge --layer ID` | Delete a layer (never the last one) or merge it into the layer below. |
| `mode8 layers order --order a,b,c` / `flatten` | Reorder the whole stack (bottom → top), or drop it and keep the flattened master. |

Every `mode8 layers` command takes `--project DIR --asset NAME`, plus `--expected-sha256` (and `--expected-layer-sha256` for `set`) to refuse the edit if someone else changed the art in the meantime. Writing a layered asset's master directly raises `LayeredAssetError`; `on_layers="flatten"` (MCP) explicitly drops the stack instead.

### Advisory Quality Checks (`--quality`)

`mode8 lint --quality` and `mode8 verify --quality` add three craft checks on top of the contract lint. They report pixel coordinates but never change the pass result unless you add `--quality-strict` (exit `1` on warnings). Pick a subset with `--quality-rules`.

| Rule | Flags |
| :--- | :--- |
| `orphan_pixels` | Isolated single pixels with no same-color neighbor (noise from diffusion or stray strokes) |
| `jaggies` | Uneven staircase steps along the outer silhouette |
| `ramp_harmony` | Muddy or broken shading ramps among the colors used (or the given palette) |

Contact sheets from `gen`, `inpaint`, `anim`, and `fx` (`--sheet`) now wrap into grouped rows of at most 1600 px; set the column count with `--sheet-cols N` (default 12). Labels use a built-in 5×7 pixel font.

---

## Supported Open-Weight ComfyUI Models

Mode 8 uses overridable JSON ComfyUI API templates (`mode8/workflows/`) with zero custom nodes required:

| Preset | Backend Model | Purpose & Notes | Env Overrides |
| :--- | :--- | :--- | :--- |
| **`kleinedit`** *(recommended)* | FLUX.2 Klein 4B (`flux-2-klein-4b-fp8.safetensors`) + Qwen3-4B CLIP + FLUX.2 VAE | Best draft adherence, anatomy, masked inpainting, and optional `--ref` style locking (Apache-2.0, ~8–13 GB VRAM). | `MODE8_KLEIN_UNET`, `MODE8_KLEIN_CLIP`, `MODE8_KLEIN_VAE` |
| **`zctrl`** | Z-Image-Turbo + Fun-ControlNet-Union (Canny) + Pixel Art LoRA | Fast Apache-2.0 alternative with strict Canny edge locking (`--strength`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_CN`, `MODE8_ZIMAGE_LORA` |
| **`style`** | Z-Image-Turbo + Pixel Art LoRA | Text-to-image portraits, isometric assets, scenes & title screens, icons, and seamless tiles (`--res`, `--midnight-sky`). | `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE`, `MODE8_ZIMAGE_LORA` |

---

## Bundled Palettes, Drafts, Rigs & Tiles

**16 palettes** (pass by short name or path to any `--palette`). Every palette keeps `#000000` out of its interior colors, reserving it for the 1px outer outline.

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

**20 archetype drafts** (`mode8 draft <name>`):
- *Side-view:* `adventurer_right`, `adventurer_left`, `humanoid_right`, `humanoid_left`, `knight_right`, `knight_left`, `quadruped_left`, `quadruped_right`, `boss_quadruped_left`, `boss_quadruped_right`, `flyer`, `slime`, `shrine`
- *Top-down, portrait & isometric:* `topdown_hero`, `portrait_bust`, `isometric_block`, `isometric_tower`
- *Sci-fi:* `mech_right`, `mech_left`, `starfighter`

**7 animation rigs** (`mode8 anim --rig <name>`, or your own `--rig-file`): `humanoid`, `quadruped`, `boss_quadruped`, `flyer`, `topdown` (idle / walk / attack / hurt), `mech` (idle / walk / fire / hurt), `vehicle` (idle / thrust / bank).

**29 deterministic tile kinds** (`mode8 tile <kind>`):
- *Terrain & structures:* `brick`, `platform`, `stair_up`, `stair_down`, `gate`, `grass`, `dirt`, `water`, `cobble`, `scifi_panel`, `iso_tile`
- *Props:* `sconce`, `torch`, `signpost`, `crate`, `chest`, `tree`
- *Weapons & pickups:* `sword`, `whip`, `whip_power`, `knife`, `potion`, `flask`, `gem`, `shard`, `heart`, `coin`, `energy_cell`
- *UI:* `hud_portrait`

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
│   ├── cli.py              # Unified JSON CLI (23 subcommands)
│   ├── project.py          # File-backed mode8.toml project, transactional layer stacks, undo journal & sparse overrides
│   ├── drafts.py           # 20 reusable 1x archetype pose drafts (side-view, top-down, portrait, isometric, sci-fi)
│   ├── gen.py              # Portable ComfyUI client: art-type profiles, JSON templates, batch submit & seed reproducibility
│   ├── inpaint.py          # Masked region regeneration (pinned-pixel safe) & style-locked cast batching
│   ├── doctor.py           # ComfyUI health/model checker (`doctor`) & Apache-2.0 model bootstrapper (`setup`)
│   ├── anim.py             # 7 zero-boiling pixel-locked rigs + custom JSON `--rig-file` support
│   ├── parts.py            # Indexed `parts.png` label-map animation, draft auto-rigging & pixel pinning
│   ├── tile.py             # 29 palette-locked deterministic tiles, props, weapons, pickups & HUD portraits
│   ├── autotile.py         # 16/47-tile blob autotiles, seam lint, Godot TileSet.tres & Tiled .tsx
│   ├── export.py           # Packed atlas PNG+JSON, Godot 4 SpriteFrames.tres, preview GIFs, .tscn scenes & lighting atlases
│   ├── importer.py         # Sprite sheet / frame folder / Aseprite import into project assets, with palette extraction
│   ├── boxes.py            # Feet pivots, hurtboxes, hitboxes, collision polygons & playable Godot 4 .tscn scenes
│   ├── maps.py             # Pixel-quantized normal maps, emission presets & masks, Godot 4 CanvasTexture & emission shader
│   ├── aseprite.py         # Pure-Python multi-layer Aseprite (.ase/.aseprite) binary reader & writer
│   ├── pixelize.py         # Adaptive chroma-key + edge despill, redmean/OKLab quantization, auto-palettes & dithering
│   ├── recolor.py          # Deterministic ramp-to-ramp palette-swap variants + Godot 4 palette-swap shader export
│   ├── fx.py               # 11 deterministic palette-locked VFX kinds (sprite-derived & standalone)
│   ├── lint.py             # Vectorized outline, structured pixel coords, interior-black & IoU/facing checks + --fix
│   ├── quality.py          # Advisory quality linter: orphan pixels, silhouette jaggies & ramp harmony
│   ├── sheet.py            # Multi-row auto-wrapping contact sheets
│   ├── font.py             # Built-in 5x7 bitmap font for crisp sheet labels
│   ├── verify.py           # Batch asset linter, animation stability check & headless xvfb Godot sprite-tracking gate
│   ├── mcp_server.py       # Stdio MCP server: 25 pipeline, project co-editing & layer tools, inline PNG previews
│   ├── studio/             # Local Starlette + WebSocket backend & zero-build Canvas2D pixel workbench UI (select, tiled, shade, palette editor, layers)
│   ├── workflows/          # Overridable ComfyUI API JSON workflow templates
│   └── palettes/           # 16 bundled non-black-interior .gpl palettes across eight genres + classic gothic
├── artkit/                 # Curated palettes + pre-generated 1x pose drafts (MIT)
├── templates/godot4/       # Pure GDScript Godot 4 HUD & animated overlay templates (MIT)
├── .github/workflows/      # GitHub Actions CI (Python 3.11–3.13, wheel packaging, Node JS tests, headless Godot 4)
├── SKILL.md                # Drop-in skill for Claude Code / T3 Code / Pi / Codex
├── CHANGELOG.md            # Release history
└── tests/                  # Offline unit, mocked-ComfyUI, MCP, Studio, layers, Node JS & headless-Chromium E2E tests
```

---

## License

- **Mode 8 toolkit (`mode8/`, `SKILL.md`):** Licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0-only)** — see [`LICENSE`](LICENSE). Anyone distributing modified versions or offering Mode 8 as a hosted/network service must share their source code under AGPLv3.
- **Generated assets:** Mode 8 claims **no copyright or license restrictions** over sprites, animations, tiles, or other artwork you generate with it (use them freely in commercial or non-commercial games; upstream recommended weights are Apache-2.0).
- **Game engine templates & ArtKit (`templates/`, `artkit/`):** Licensed under the **MIT License** ([`templates/LICENSE`](templates/LICENSE), [`artkit/LICENSE`](artkit/LICENSE)) so you can drop HUD scripts, overlay templates, palettes, and pose drafts straight into any commercial or proprietary game without copyleft obligations.
