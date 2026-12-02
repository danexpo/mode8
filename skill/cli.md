# Mode 8 — CLI Reference (28 Subcommands)

Query live schema & vocabularies any time:
- `mode8 schema [--section cli|mcp|exit_codes|formats|project|http|limits]`
- `mode8 list [palettes|archetypes|tiles|rigs|templates|art-types|fx|materials|formats]`
- `mode8 help <command>` / `mode8 <command> --help`

Global output flags (accepted anywhere on the line):
- `--json` / `--human` (mutually exclusive; default: human on TTY, JSON when piped; or `MODE8_FORMAT=json|human`)
- `-q` / `--quiet` (print nothing on success; errors and failed checks still print)

Inside a `mode8.toml` project, `--palette`, `gen --size`, and `--project-root` default to the project config.

---

## Start & Diagnostics

- **`mode8 init [directory]`** — Create an empty project or scaffold a runnable Godot 4 starter.
  - Flags: `--name`, `--default-palette`, `--default-size WxH` (default `64x72`), `--comfy-url`, `--template platformer|topdown|isometric|scifi`, `--force`, `--list-templates`, `--refresh-godot`, `--assets a,b`
- **`mode8 list [what]`** — List valid names (`palettes` 16, `archetypes` 20, `tiles` 60, `rigs` 8, `templates` 4, `art-types` 6, `fx` 14, `materials` 25, `formats` 20).
- **`mode8 doctor`** — Check ComfyUI, models, extras, Godot, and `comfy_start` opt-in (`MODE8_COMFY_START` / `mode8.toml comfy_start`). Flags: `--comfy-url`, `--preset kleinedit|style`.
- **`mode8 setup`** — Download Apache-2.0 models into a ComfyUI install (resumes partial downloads, honors `HF_ENDPOINT`). Flags: `--comfy-dir DIR`, `--preset`, `--dry-run`.
- **`mode8 schema`** — Print the deterministic v1 contract JSON. Flags: `--section cli|mcp|exit_codes|formats|project|http|limits`.

## Local AI Generation (ComfyUI)

ComfyUI URL precedence: `--comfy-url` > `COMFY_URL` > nearest `mode8.toml comfy_url` > `http://127.0.0.1:8188`.

- **`mode8 gen PROMPT --out PNG`** — Grid-snapped, palette-locked local diffusion.
  - `--art-type sprite|topdown|portrait|isometric|scene|icon` (`tile` is removed — use `mode8 tile` / `mode8 autotile`)
  - `--preset kleinedit|style` (`kleinedit` requires `--draft`, refused before ComfyUI without it)
  - `--draft PNG`, `--prompt-mode auto|raw`, `--ref PNG`, `--size WxH`, `--res N`
  - `--passes 1|2` (default `2` with `--draft`, else `1`)
  - `--bg transparent|fill|keep` (portraits default `fill`, scenes default `keep`; `corners`/`opaque`/`none` refused)
  - `--palette NAME|PATH`, `--colors N`, `--metric oklab|redmean` (default `oklab`), `--dither none|bayer4|bayer2|checker` (default `none`)
  - `--key-color auto|magenta|green|cyan|blue|yellow|orange|#rrggbb`, `--key-tol N`, `--no-despill`
  - `--outline-black` / `--no-outline-black` (default: darkest color only if unoutlined)
  - `--tile-x` / `--no-tile-x`, `--tile-y` / `--no-tile-y`, `--midnight-sky`
  - `--n 1..16`, `--seed N`, `--min-pose-match 0..1`, `--backend-wait S` (default 30)
  - `--keep-candidates DIR`, `--sheet PNG`, `--sheet-cols N`, `--workflow JSON`, `--comfy-url URL`
- **`mode8 icons ITEM... --out-dir DIR`** — Draw a style-matched set of up to 16 inventory icons.
  - Flags: `--palette`, `--colors`, `--size`, `--n`, `--seed`, `--sheet`, `--keep-candidates`, `--comfy-url`.
- **`mode8 inpaint MASTER PROMPT --mask PNG --palette PAL --out PNG`** — Regenerate a masked region while keeping `--pins` pixels intact.
  - Flags: `--pins`, `--preset`, `--passes 1|2` (default `2`), `--n`, `--seed`, `--no-outline-black`, `--key-tol`, `--sheet`, `--sheet-cols`, `--keep-candidates`, `--workflow`, `--comfy-url`.
- **`mode8 cast MANIFEST.json --out-dir DIR`** — Batch-generate a style-locked cast (outline policy follows `gen` unless manifest sets `outline_black: true`).
  - Flags: `--style-ref`, `--dry-run`, `--passes 1|2` (default `2`), `--comfy-url`.

## Procedural Creation (CPU, Deterministic)

- **`mode8 draft [archetype] --out PNG`** — Shaded pose blockout, or blockout from a concept image (`--source`).
  - Flags: `--pose NAME` (see `mode8 list archetypes`), `--source PNG`, `--palette`, `--size WxH`, `--colors N`, `--key-color`.
- **`mode8 tile KIND --out PNG`** — 60 deterministic terrain tiles, side-view platformer blocks, isometric pieces, sci-fi kits, props, weapons, pickups, and HUD portraits.
  - Flags: `--palette`, `--size WxH`, `--source PNG`, `--variant N`, `--variants N` (weighted calm/light/feature seamless variants), `--outline-black` (default: darkest palette color), `--shadow` (writes `<out>_shadow.png`).
- **`mode8 autotile SOURCE --out-dir DIR`** — Blob-16 / Blob-47 terrain sets and two-terrain transitions (`grass_dirt`, `grass_water`, `dirt_water`) with Godot 4 TileSet (physics + weighted probabilities) and Tiled `.tsx`.
  - Flags: `--name`, `--palette`, `--layout blob16|blob47`, `--formats godot,tiled`, `--godot-res-prefix`, `--border-px`, `--style` (includes `grass`, `dirt`, `water`, `curb`, ...), `--view topdown|side`, `--outline-color`, `--size`, `--variant`, `--interior-variants` (default 8 for organic terrains), `--no-physics`, `--occluders`.
- **`mode8 ui --out-dir DIR`** — Palette-locked 9-slice UI kit + Godot 4 StyleBoxes, Theme, health bar, and preview scene (`format_version` 3, 4.5:1 text contrast).
  - Flags: `--kinds all|<list>` (`dialog_box,panel,button,slot_frame,health_bar,checkbox,slider,tab,tooltip,cursor`), `--style bevel|flat|rounded|scifi`, `--palette`, `--materials body=stone,accent=gold,...`, `--font builtin|none|PATH.fnt`, `--name ui`, `--formats png,json,godot`, `--size WxH`, `--studs` (bevel corner studs, opt-in), `--outline-black` (default: darkest palette color), `--preview PNG`, `--preview-scale N`, `--sheet`, `--godot-res-prefix`.
  - Re-export edited piece: `--source PNG --margins L,T,R,B --kinds <piece>` (cannot combine with `--size`, `--style`, `--studs`, `--outline-black`, `--preview`).
- **`mode8 font --out-dir DIR`** — 5×9 bitmap font (191 Latin-1 glyphs + kerning by default; `--charset ascii`, `--no-kern` for 95 unkerned ASCII).
  - Flags: `--name`, `--color`, `--outline`, `--shadow`, `--scale 1..16`, `--mono`, `--charset latin1|ascii`, `--no-kern`, `--formats png,fnt,json`.
- **`mode8 fx --kinds A,B --out-dir DIR`** — 14 palette-locked VFX kinds (6 sprite-derived needing `--source`: `hitflash`, `dissolve`, `spawn`, `shatter`, `afterimage`, `outline_pulse`; 8 standalone, 8 frames default: `impact`, `slash_arc`, `explosion`, `smoke_puff`, `sparkle`, `dust_puff`, `heal`, `pickup`). Writes `<prefix or fx>.anim.json`.
  - Flags: `--source`, `--palette`, `--frame-count N`, `--outline ramp|black|none`, `--size WxH`, `--seed`, `--prefix`, `--sheet`, `--sheet-cols`.
- **`mode8 pixelize SOURCE --out PNG`** — Grid-aware pixelization (same core as `gen`).
  - Flags: `--size WxH`, `--palette`, `--colors N`, `--bg transparent|fill|keep`, `--metric oklab|redmean`, `--dither`, `--preview`, `--no-despill`.
- **`mode8 recolor INPUTS... --out-dir DIR`** — Material-aware palette swaps + Godot 4 palette-swap shader.
  - Flags: `--source-palette`, `--target-palette`, `--color-map JSON`, `--shader`, `--variants name=palette,...`, `--name`, `--godot-res-prefix`.

## Animation, Checks & Export

- **`mode8 parts IMAGE --out PNG`** — Generate or propose an indexed part-label map (`--rig`, `--facing`, `--propose`, `--overlay`).
- **`mode8 anim MASTER --out-dir DIR`** — Boil-free animation frames using 8 built-in rigs (`humanoid`, `quadruped`, `boss_quadruped`, `flyer`, `topdown`, `mech`, `vehicle`, `blob`) or `--rig-file`. Writes `<prefix>.anim.json` with `durations` (ticks) and `stride_px` (legged walks).
  - Flags: `--rig`, `--rig-file`, `--archetype`, `--parts`, `--prefix`, `--facing left|right`, `--frames LIST`, `--sheet`, `--sheet-cols`.
  - On `assets/<name>/master.png`, default prefix is `<name>` (plain animation names on export).
- **`mode8 lint SPRITE`** — Contract lint + measured `--art-type` gates + advisory `--quality` (`orphan_pixels`, `jaggies`, `ramp_harmony`).
  - Flags: `--size`, `--palette`, `--draft`, `--min-pose-match`, `--art-type`, `--dither-ok`, `--max-colors`, `--check-interior-black`, `--no-allow-outline-black`, `--fix`, `--out`, `--metric`, `--quality`, `--quality-strict`, `--quality-rules`.
- **`mode8 verify`** — Batch asset/animation verification and headless Godot scene rendering/probes.
  - Flags: `--assets-dir`, `--palette`, `--check-interior-black`, `--exclude`, `--check-anim`, `--max-foot-drift`, `--max-bbox-jitter`, `--include-root`, `--godot-project`, `--probe-scene`, `--max-dx`, `--godot-bin`, `--render-scene`, `--render-golden`, `--render-frame`, `--render-max-diff`, `--quality`, `--quality-strict`, `--quality-rules`.
  - Deforming rigs (`blob`) skip bbox-size checks; airborne/pose frames list skipped checks in `skipped_checks`.
- **`mode8 export INPUTS...`** — Export frames or a project asset (`mode8 export ASSET` inside a project writes to `godot/art/ASSET` or `exports/ASSET`, `--out-dir` optional).
  - Formats (`--formats`): `atlas`, `godot`, `gif` (default), `godot_scene`, `normal`, `emission`, `pixi`, `phaser`, `love2d` (writes MIT `mode8_sprite.lua`), `css`, `indexed`, `unity` (experimental: `.meta` + `.anim` + `.controller`).
  - Flags: `--out-dir`, `--name`, `--palette`, `--fps`, `--animations JSON`, `--gif-scale`, `--gif-transparent`, `--godot-res-prefix`, `--padding`, `--extrude N`, `--power-of-two`, `--parts`, `--master`, `--facing`, `--scene-kind auto|character|static|sprite`, `--no-actor-script`, `--box-overrides JSON`, `--bevel auto|N`, `--relief`, `--strength`, `--levels`, `--emissive auto|neon|flame|none|#rrggbb,...`, `--emissive-min-chroma`, `--emissive-min-lightness`, `--emissive-exclude`, `--pixels-per-unit`, `--guid-namespace`.
- **`mode8 maps INPUTS... --out-dir DIR`** — Per-sprite `<stem>_n.png` normal maps and `<stem>_e.png` emission masks (emission `auto` lights only real light sources).
  - Flags: `--parts`, `--bevel`, `--relief`, `--strength`, `--levels`, `--emissive*`, `--name`.
- **`mode8 aseprite export|import`** — Pure-Python `.ase`/`.aseprite` writer & reader (honors timing sidecars and per-frame ticks).
  - `export [inputs...] --out FILE` or `--project-root DIR --asset NAME [--layered] [--fps N] [--palette PAL] [--color-depth 8|32]`
  - `import SOURCE --out-dir DIR [--prefix NAME]`

## Project, Layers & Servers

- **`mode8 import SOURCE --name ASSET`** — Import sheet/strip, frame folder, or `.aseprite` into a project.
  - Flags: `--project-root`, `--cell-size WxH`, `--cols`, `--rows`, `--margin`, `--spacing`, `--keep-empty`, `--frame-names`, `--palette`, `--master-frame`, `--fps`, `--art-type`, `--layers flatten|keep`.
- **`mode8 layers <list|add|set|delete|reorder|merge-down|flatten>`** — Journaled, undoable layer-stack edits (`--project-root`, `--asset`, `--expected-sha256`, `--actor`).
  - `add`: `--image-path`, `--name`, `--layer-id`, `--opacity 0..255`, `--visible|--hidden`, `--position top|bottom|above:ID|below:ID`.
  - `set`: `--layer-id`, `--image-path`, `--name`, `--opacity`, `--visible|--hidden`, `--expected-layer-sha256`.
  - `delete` / `merge-down`: `--layer-id`. `reorder`: `--order id1,id2,...` (bottom → top). `flatten`: drops stack, keeps master.
- **`mode8 studio [directory]`** — Launch localhost pixel editor (`--host`, `--port`, `--no-browser`, `--comfy-url`, `--allow-host`).
- **`mode8 mcp`** — Run stdio MCP server.

## Documented Limits (`mode8 schema --section limits`)

Canvas side ≤ 1024 px (FX ≤ 512, Studio image ≤ 4096), packed atlas ≤ 8192 px, frames/export ≤ 256, sheet cells ≤ 4096, `--gif-scale` & `font --scale` ≤ 16, `--padding` ≤ 64, `--fps` ≤ 60, `--n` ≤ 16, layers ≤ 32, output names 1–128 chars `[A-Za-z0-9_.-]` (alphanumeric start, no `..`).
