---
title: Glossary
summary: The words Mode 8 uses, from actor to zero-boiling, each in a sentence or two with a link to more.
order: 130
---

# Glossary

Mode 8 uses a handful of words in a precise way across the CLI, MCP, Studio and these docs. Here they are in one place, alphabetically, each with a pointer to where it matters.

## A

- **Actor**: who made an edit, recorded in the journal. One of `human` (Studio's default), `agent` (MCP tools) or `cli` (the command line). See [Humans and Agents](../concepts/humans-and-agents.md).
- **Anchor**: how `verify --check-anim` judges a frame's position. *Grounded* animations must keep their feet on the `idle` foot line; *airborne* ones (`jump`, `fall`, `hurt`, `hit`, `knockback`) are only checked for horizontal drift, and the checks they skip are listed in `skipped_checks`. See [Animation](../guides/animation.md).
- **Archetype**: a built-in 1x pose template for a draft, such as `knight_right`, `quadruped_left`, `slime` or `isometric_block`. `mode8 draft --help` lists all of them.
- **Art type**: a genre profile (`sprite`, `portrait`, `isometric`, `topdown`, `scene`, `icon`, `tile`) that supplies sensible defaults for generation: preset, size, background, outline, metric, dither and tiling. See [Art Types](../concepts/art-types.md).
- **AssetExistsError**: the error for creating or importing an asset under a name that is already taken, exit code `2` (Studio 409), with extras `asset` and `path`. It is an `InputError`, and in Python also a `FileExistsError`.
- **Asset**: one piece of art in a project, stored in `assets/<name>/` with its master, sidecar and optional draft, parts, pins, layers, frames and overrides. See [Project Format](project-format.md).
- **Atlas**: one PNG that packs every animation frame, plus JSON describing where each frame is. Most export formats build on it. See [Engine Formats](engine-formats.md).
- **Autotile**: a set of tiles generated from one base tile so edges and corners join up automatically, as a 16-tile or 47-tile blob layout with a Godot TileSet or Tiled TSX. See [Tiles and Autotiles](../guides/tiles-and-autotiles.md).

## B

- **BMFont**: the AngelCode bitmap-font text format (`.fnt` plus a PNG atlas) that `mode8 font` writes for the built-in 5x9 pixel font (7 px caps, 2 px descenders, proportional). See [Bitmap Fonts](../guides/bitmap-fonts.md).
- **Boxes**: per-frame gameplay rectangles (hitbox and hurtbox) plus a pivot and collision polygon, detected from the sprite and written into the atlas JSON and Godot scenes. See [Godot](../guides/godot.md).

## C

- **Candidate**: one of the `--n` images a generation renders. Mode 8 lints every candidate and keeps the best; Studio lets you compare and accept one. See [Generating Sprites](../guides/generating-sprites.md).
- **Check command**: a command whose report has a top-level `pass` and that exits `1` when it is `false`, such as `lint`, `verify` or `doctor`. See [Output Envelope and Exit Codes](output-envelope.md).
- **Chroma key**: the flat background color a generated image is rendered on, keyed out to transparency before palette snapping. `--key-color` picks it (default `auto`: the color furthest from the palette); *despill* then cleans key-tinted edge pixels. `gen` and `pixelize` despill by default (`--no-despill` turns it off; the pixelize report says `despill`).
- **ConflictError**: the error you get when a write passes `expected_sha256` and the file has changed since you read it. Nothing is overwritten. See [Troubleshooting](troubleshooting.md#conflicterror).
- **Contract**: the set of names, shapes, codes, formats and limits that Mode 8 1.x promises not to break. See [Stability and Versioning](stability-and-versioning.md).

## D

- **Dither**: an optional pattern used when mapping colors onto a palette: `none`, `bayer2`, `bayer4` or `checker`.
- **Draft**: a small 1x pose drawing (from an archetype, or your own) that guides generation and defines the silhouette. See [Drafts, Rigs and Parts](../concepts/drafts-rigs-and-parts.md).

## E

- **Emission map**: an image of the pixels that should glow (eyes, visors, flames), selected by `--emissive` presets or colors, exported with a Godot shader. See [Lighting Maps](../guides/lighting-maps.md).
- **Envelope**: the shape every result has on every surface: `{"ok": true, ...}` or `{"ok": false, "error": {"type", "msg", ...}}`. See [Output Envelope and Exit Codes](output-envelope.md).
- **`expected_sha256`**: the SHA-256 of the file as you last read it, passed with a write so Mode 8 can refuse it if someone changed the file in between. On the CLI it is `--expected-sha256`.
- **Experimental**: marked as allowed to change in a minor release. In 1.0 that is the `unity` export format and the quality `score`.

## F

- **`failure`**: a problem reported *inside* a successful report (a doctor probe, a job, a candidate), as `{"type", "msg"}` or `null`. Not to be confused with the `error` envelope.
- **Flatten**: merge a layer stack back into a single flat `master.png` and drop the layers.
- **Frame**: one image of an animation. Rig output lives in `assets/<name>/frames/<frame>.png`; exports name frames after their files.

## G

- **Golden files**: the pinned snapshots in `tests/golden/` that make a change to the contract fail the test suite until it is reviewed.

## H

- **Hitbox / hurtbox**: the per-frame rectangles where a sprite deals damage (hitbox) and can take it (hurtbox), written into `godot_scene` exports. See [Godot](../guides/godot.md).

## I

- **Indexed PNG**: a palette-based (mode `P`) PNG where each pixel is a palette index; index 0 is transparent. The `indexed` export format writes one plus a `.hex` palette.
- **InputError**: the error type for an invalid value you supplied, exit code `2`. `NotFoundError`, `AssetExistsError`, `NothingToUndoError` and `NothingToRedoError` are kinds of InputError.
- **Interior black**: pure black (`#000000`) inside a sprite's body rather than on its 1px outline. `lint --check-interior-black` flags it.

## J

- **Job**: a background generation (or inpaint) run started from Studio, with progress events and candidates to accept. Jobs need ComfyUI. See [Studio HTTP API](studio-http-api.md).
- **Journal**: `.mode8/history.jsonl`, the project's append-only record of every edit: who, what, which files and their before and after hashes. Undo and redo work from it. See [Layers and History](../concepts/layers-and-history.md).

## L

- **Layer stack**: an asset's ordered list of layers (bottom to top) in `layers/layers.json`. `master.png` always equals the flattened visible layers. See [Layers and History](../concepts/layers-and-history.md).
- **LayeredAssetError**: the refusal you get when you try to replace the whole master of an asset that has layers; edit a layer instead, or flatten on purpose.
- **Limit**: a documented cap on a size, count or body, such as 1024 px per canvas side or 60 fps. Over a limit is an `InputError`. See [Limits](limits.md).
- **Lint**: Mode 8's hard pixel-art checks: binary alpha, size, palette, color count, silhouette against the draft, and optionally interior black. See [Quality Checks](../guides/quality-checks.md).

## M

- **Master**: an asset's canonical sprite, `master.png`. Animation frames, exports and maps are derived from it.
- **MCP**: the Model Context Protocol. `mode8 mcp` serves Mode 8's tools to agents over stdio. See [MCP Tools](mcp-tools.md).
- **Metric**: the color-distance formula used when mapping colors onto a palette: `redmean` or `oklab`.

## N

- **Nine-slice (9-slice)**: a UI image split into a 3x3 grid by four margins, so the corners stay crisp while the middle stretches. `mode8 ui` writes 9-slice kits. See [UI Kits](../guides/ui-kits.md).
- **Normal map**: an image that encodes surface direction per pixel so 2D lights can shade a sprite. The `normal` export writes one with a Godot `CanvasTexture`. See [Lighting Maps](../guides/lighting-maps.md).

## O

- **Outline**: the 1px pure-black outer border Mode 8 sprites use. It is the one place `#000000` belongs.
- **Override**: a sparse, per-frame hand edit stored in `overrides/<frame>.png` on top of the rig output: transparent pixels inherit, alpha `1` erases, alpha `2` or more paints. Re-rigging keeps your overrides.

## P

- **Palette**: the fixed list of colors an asset may use. Mode 8 ships 16 of them and accepts your own `.gpl`, `.hex` or `.txt` files. See [Palettes](../concepts/palettes.md) and [Bundled Palettes](bundled-palettes.md).
- **Parts map**: `parts.png`, an indexed label image that says which pixels belong to which body part (head, arm, leg...), so a rig can move them separately. See [Drafts, Rigs and Parts](../concepts/drafts-rigs-and-parts.md).
- **`pass`**: the top-level verdict of a check command; `false` means exit code `1`.
- **Pins**: `pins.png`, a mask of hand-painted pixels (alpha 128 or more) that AI regeneration and inpainting keep instead of repainting.
- **Pivot**: the anchor point of a sprite, at its feet, shared by the engine exports so characters stand on the ground.
- **Pixelize**: find the pixel grid a render was drawn on, resample one color per art pixel, key its background, cluster its colors (onto a palette or an auto palette) and reduce it to the target size (`mode8 pixelize`, and every `mode8 gen` candidate).
- **Pose match**: how well a generated sprite's silhouette matches its draft (0..1, `pose_match`); advisory unless `--min-pose-match` sets a gate.
- **Preset**: a ComfyUI workflow and model set for generation: `kleinedit` (repaints a pose draft, the default) or `style` (text to image).
- **Project**: a directory with a `mode8.toml`, an `assets/` folder and a `.mode8/` journal, shared by Studio, the CLI and agents. See [Projects](../concepts/projects.md).
- **ProjectVersionError**: the refusal you get when a project's `mode8.toml` declares a newer format than your Mode 8 supports. Upgrade Mode 8.

## Q

- **Quality report**: advisory checks (orphan pixels, jaggies, ramp harmony) added by `lint --quality`. Its `score` is experimental. See [Quality Checks](../guides/quality-checks.md).

## R

- **Report**: the JSON object a successful command prints, `{"ok": true, ...}` plus its own keys.
- **Rig**: a recipe that moves a master's pixels into animation frames: one of the built-in rigs (`humanoid`, `quadruped`, `boss_quadruped`, `flyer`, `topdown`, `mech`, `vehicle`) or a custom JSON rig file. See [Animation](../guides/animation.md).

## S

- **Schema**: `mode8 schema`, one JSON document that describes every command, flag, MCP tool, Studio route, exit code, format and limit of the installed version. The reference pages are generated from it.
- **Sidecar**: `master.m8.json`, the provenance record next to an asset's master: palette, size, prompt, seed, lint result, frames and more. See [Project Format](project-format.md#the-sidecar).
- **Snapshot**: a content-addressed copy of a file version in `.mode8/snapshots/`, which is what undo restores from.
- **Stale**: an asset whose animation frames were rendered from a different master, rig or parts map than the current ones. Re-run the rig to refresh them.
- **Starter template**: a ready-made project (`platformer`, `topdown`, `isometric`, `scifi`) with a palette and deterministic CPU-generated assets, created by `mode8 init --template`. See [Starter Templates](../getting-started/starter-templates.md).
- **Studio**: `mode8 studio`, the local browser workbench for painting, animating, generating and exporting, which edits the same project files as the CLI and agents. See [Studio](../guides/studio.md).

## T

- **Timing sidecar**: `<prefix>.anim.json`, written by `mode8 anim` next to its frames, recording each animation's frames, `fps` and `loop` so that `export` and `import` keep the timing. See [Engine Formats](engine-formats.md#animation-timing).

## U

- **UsageError**: the error type for a command line that cannot be parsed (unknown flag, invalid choice), exit code `2`, with the usage line in `error.usage`.

## W

- **Wrap-shift**: moving an asset's pixels with wrap-around (what leaves one edge re-enters on the other), applied to the master, every layer, the pins and the parts map at once. Handy for fixing seams in tiles.

## Z

- **Zero-boiling**: animation without frame-to-frame flicker. Because frames are made by moving the master's own pixels instead of generating each frame separately, faces and colors stay locked. See [Animation](../guides/animation.md).

## See also

- [FAQ](faq.md) for short answers to common questions.
- [Project Format](project-format.md) for the files behind many of these terms.
