# Mode 8 — MCP Tools & Co-Editing Reference (31 Tools)

Run `mode8 mcp` as a stdio MCP server. Every tool returns `{"ok": true, "tool": "<name>", ...}` (often plus an inline zoomed PNG preview) or `{"ok": false, "tool": "<name>", "error": {"type", "msg", ...}}`. Unknown arguments and mistyped enum values include `suggestions`.

Read-only resources:
- `mode8://palettes` — `{"ok": true, "palettes": [...]}`
- `mode8://archetypes` — `{"ok": true, ...}`

---

## Tool Inventory (31 Tools)

### Generation & Local AI (4)
- **`mode8_draft`** (`out`; optional `archetype`, `pose`, `source`, `palette`, `size`, `colors`, `key_color`) — Shaded blockout or concept-to-draft.
- **`mode8_gen`** (`prompt`, `out`; optional `art_type`, `preset`, `draft`, `prompt_mode`, `ref`, `size`, `res`, `passes` [default 2 with draft], `bg` [`transparent|fill|keep`], `palette`, `colors`, `metric`, `dither`, `key_color`, `outline_black`, `tile_x`, `tile_y`, `n`, `seed`, `min_pose_match`, `backend_wait`, `keep_candidates`, `sheet`, `comfy_url`). Note: `art_type: "tile"` is removed.
- **`mode8_inpaint`** (`master`, `mask`, `prompt`, `palette`, `out`; optional `pins`, `preset`, `passes` [default 2], `n`, `seed`, `outline_black`, `key_tol`, `sheet`, `keep_candidates`, `workflow`, `comfy_url`).
- **`mode8_icons`** (`items`, `out_dir`; optional `palette`, `colors`, `size`, `n`, `seed`, `sheet`, `keep_candidates`, `comfy_url`) — Matching set of up to 16 inventory icons.

### Procedural Art & Animation (8)
- **`mode8_anim`** (`master`, `out_dir`; optional `rig`, `rig_file`, `archetype`, `facing`, `frames`, `prefix`, `sheet`, `sheet_cols`) — Boil-free animation frames + `<prefix>.anim.json` with `durations` and `stride_px`.
- **`mode8_tile`** (`kind`, `out`; optional `palette`, `size`, `source`, `variant`, `variants`, `outline_black` [default false: darkest palette color], `shadow`).
- **`mode8_autotile`** (`source`, `out_dir`; optional `name`, `palette`, `layout`, `formats`, `godot_res_prefix`, `border_px`, `style`, `view`, `outline_color`, `size`, `variant`, `interior_variants`, `physics`, `occluders`).
- **`mode8_fx`** (`kinds`, `out_dir`; optional `source`, `palette`, `frame_count`, `outline` [`ramp|black|none`], `size`, `seed`, `prefix`, `sheet`, `sheet_cols`).
- **`mode8_recolor`** (`inputs`, `out_dir`; optional `source_palette`, `target_palette`, `color_map`, `shader`, `variants`, `name`, `godot_res_prefix`).
- **`mode8_ui`** (`out_dir`; optional `kinds`, `style`, `palette`, `materials`, `font`, `name`, `formats`, `size`, `source`, `margins`, `studs`, `outline_black` [default false: darkest palette color], `preview`, `preview_scale`, `sheet`, `godot_res_prefix`).
- **`mode8_font`** (`out_dir`; optional `name`, `color`, `outline`, `shadow`, `scale`, `mono`, `charset` [`latin1|ascii`], `kern` [default true], `formats`).
- **`mode8_pixelize`** (`source`, `out`; optional `size`, `palette`, `colors`, `bg` [`transparent|fill|keep`], `metric`, `dither`, `despill`).

### Export, Import & Verification (7)
- **`mode8_export`** (pass `inputs` + `out_dir`, or `project_root` + `asset`; optional `name`, `formats`, `palette`, `fps`, `animations`, `gif_scale`, `gif_transparent`, `godot_res_prefix`, `padding`, `extrude`, `power_of_two`, `parts`, `master`, `facing`, `scene_kind`, `actor_script`, `box_overrides`, `bevel`, `relief`, `strength`, `levels`, `emissive`, `emissive_min_chroma`, `emissive_min_lightness`, `emissive_exclude`, `pixels_per_unit`, `guid_namespace`).
- **`mode8_maps`** (`inputs`, `out_dir`; optional `parts`, `bevel`, `relief`, `strength`, `levels`, `emissive`, `emissive_min_chroma`, `emissive_min_lightness`, `emissive_exclude`, `name`).
- **`mode8_import`** (`source`, `project_root`, `name`; optional `cell_size`, `cols`, `rows`, `margin`, `spacing`, `keep_empty`, `frame_names`, `palette`, `master_frame`, `fps`, `art_type`, `layers` [`flatten|keep`]).
- **`mode8_lint`** (`sprite`; optional `size`, `palette`, `draft`, `min_pose_match`, `art_type`, `dither_ok`, `max_colors`, `check_interior_black`, `fix`, `out`, `quality`, `quality_rules`).
- **`mode8_verify`** (optional `assets_dir`, `palette`, `check_anim`, `include_root`, `max_foot_drift`, `max_bbox_jitter`, `godot_project`, `probe_scene`, `max_dx`, `render_scene`, `render_golden`, `render_frame`, `render_max_diff`, `quality`, `quality_rules`).
- **`mode8_check_animation`** (`frames`; optional `max_foot_drift`, `max_bbox_jitter`).
- **`mode8_doctor`** (optional `comfy_url`, `preset`).

### Project Co-Editing & Layer Stacks (12)
- **`mode8_project_init`** (`project_root`; optional `template` [`platformer|topdown|isometric|scifi`], `name`, `force`, `refresh_godot`, `assets`).
- **`mode8_project_info`** (`project_root`) — Project config, assets, palettes.
- **`mode8_project_get_asset`** (`project_root`, `asset`) — Asset metadata, `master_sha256`, layer summary, inline preview.
- **`mode8_project_create_asset`** (`project_root`, `name`; optional `archetype`, `art_type`, `palette`, `size`). Raises `AssetExistsError` if name is taken.
- **`mode8_project_save_master`** (`project_root`, `asset`, `image_path`; optional `expected_sha256`, `respect_pins` [default true], `on_layers` [`error|flatten`, default `error`], `op`).
- **`mode8_project_save_override`** (`project_root`, `asset`, `frame`, `image_path`) — Sparse per-frame hand-edit override.
- **`mode8_project_history`** (`project_root`, `asset`; optional `limit`).
- **`mode8_project_undo`** / **`mode8_project_redo`** (`project_root`, `asset`) — Shared undo/redo with Studio; responses include `can_undo`, `can_redo`, `next_undo_op`, `next_redo_op`, `undo_deletes_asset`, `undo_restores_asset`, `switch_to`.
- **`mode8_project_layers`** (`project_root`, `asset`) — Stack bottom → top with per-layer `sha256`, `master_sha256`, and previews.
- **`mode8_project_save_layer`** (`project_root`, `asset`, `image_path`; optional `layer_id` [omit to add], `name`, `visible`, `opacity`, `position` [`top|bottom|above:<id>|below:<id>`], `expected_sha256`, `expected_layer_sha256`, `respect_pins`).
- **`mode8_project_edit_layers`** (`project_root`, `asset`, `action` [`init|set|reorder|delete|duplicate|merge_down|flatten`]; optional `layer_id`, `name`, `visible`, `opacity`, `order`, `expected_sha256`).

---

## Co-Editing Protocol (Human in Studio + Agent on MCP)

1. **Always read before writing:** Call `mode8_project_get_asset` (and `mode8_project_layers` if `layered: true`) to capture `master_sha256` (and per-layer `sha256`).
2. **Pass `expected_sha256` on every write:** Never omit it to force a write. On `ConflictError` (`error.conflict: true`, `expected_sha256`, `actual_sha256`), re-read the asset, re-apply your edit onto the human's latest pixels, and write again with the new SHA-256.
3. **Never flatten layers silently:** `mode8_project_save_master` defaults to `on_layers="error"` and returns `LayeredAssetError` (`error.layered`, `error.layer_count`) on layered assets. Edit or add a single layer with `mode8_project_save_layer` instead. Pass `on_layers="flatten"` ONLY when the human explicitly asks to discard the layer stack.
4. **Respect pins and overrides:** Keep `respect_pins=true` so human-pinned pixels survive AI repaints. Use `mode8_project_save_override` for single-frame tweaks instead of overwriting `master.png`.
5. **Check undo safety:** Before calling `mode8_project_undo`, inspect `next_undo_op` and `undo_deletes_asset` (duplicated and created assets set `undo_deletes_asset: true`).
6. **Project palettes:** Palettes saved or imported in Studio live in `palettes/<name>.gpl`. Studio, MCP project tools, and `mode8 import --palette` find them by short name; standalone CLI commands need `--palette palettes/<name>.gpl`.
