---
title: Quality Checks
summary: Catch broken pixels with mode8 lint and mode8 verify, repair them with --fix, and get advisory craft feedback on orphan pixels, jaggies and shading ramps with --quality.
order: 150
---

# Quality Checks

Mode 8 checks art at two levels. **Lint** is strict and objective: binary transparency, the right size, only palette colors, no pure black inside the body, the silhouette matching its draft. A sprite that fails lint is broken for a game engine, and the command exits `1`. **Quality checks** are advisory craft feedback: stray single pixels, uneven staircase edges, muddy shading ramps. They point at things a pixel artist would tidy up, but they never fail a build unless you ask them to.

The examples run inside the platformer starter project (`mode8 init my-game --template platformer`).

## Lint one sprite

```bash
$ mode8 lint assets/hero/master.png --palette nes_master_gothic
{"ok": true, "file": "assets/hero/master.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 497, "colors": 5, "components": 1}}
```

Always lint against the palette the sprite was made with. The checks:

| Rule | Fails when | Turned on by |
|---|---|---|
| `alpha` | A pixel is semi-transparent | always |
| `empty` | The sprite has no opaque pixels | always |
| `stray` | More than two pixels sit in tiny detached islands (one or two are only a warning) | always |
| `palette` | A color is not on the palette (pure black is allowed for the outline) | `--palette` |
| `size` | The sprite isn't the expected size | `--size WxH` |
| `max_colors` | More colors than allowed | `--max-colors N` |
| `interior_black` | `#000000` appears inside the body, not just on the outer outline | `--check-interior-black` |
| `silhouette` | The sprite overlaps its pose draft less than `--min-iou` (default 0.6) | `--draft PATH` |
| `facing` | The sprite matches the mirrored draft clearly better than the draft itself | `--draft PATH` |

`--no-allow-outline-black` forbids black even on the outline.

The starter hero passes even the strictest settings:

```bash
$ mode8 lint assets/hero/master.png --palette nes_master_gothic --size 32x36 --draft assets/hero/draft.png --check-interior-black
{"ok": true, "file": "assets/hero/master.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 497, "colors": 5, "components": 1, "interior_black_pixels": 0, "draft_iou": 0.734, "draft_iou_mirrored": 0.504}}
```

The silhouette matches its draft (`draft_iou` 0.734 against 0.504 mirrored, so it faces the right way) and no pure black sits inside the body.

Errors come with exact pixel coordinates. Frames from `mode8 anim` are worth this check: the animator re-inks an outline around every moved part, and where parts overlap that outline can end up *inside* the body. Here is a walk frame made in [Animation](animation.md):

```bash
$ mode8 lint anim/hero/hero_walk_2.png --palette nes_master_gothic --check-interior-black
{"ok": true, "file": "anim/hero/hero_walk_2.png", "size": [32, 36], "pass": false, "errors": [{"rule": "interior_black", "msg": "18 pure-black pixels inside the sprite body (#000000 is reserved for the 1px outer outline): (22,14) (12,15) (12,16) (12,17) (12,18) (12,19) (11,20) (12,20) (11,21) (12,21) ... (+8 more)", "pixels": [[22, 14], [12, 15], ...], "pixel_count": 18}], "warnings": [], "metrics": {"opaque_pixels": 459, "colors": 5, "components": 1, "interior_black_pixels": 18}}
```

It exits `1`. Note `"ok": true`: the command worked, the *check* failed. `ok: false` with exit `2` is reserved for bad input, such as a file that doesn't exist:

```bash
$ mode8 lint drafts/nope.png
{"ok": false, "error": {"type": "NotFoundError", "msg": "sprite not found: drafts/nope.png", "path": "drafts/nope.png"}}
```

See [Output Envelope](../reference/output-envelope.md) for the full set of exit codes.

## Fix what lint finds

`--fix` repairs the mechanical problems: it makes alpha binary, removes stray islands, snaps off-palette pixels to the nearest palette color, and, together with `--check-interior-black`, recolors interior black. Here is a deliberately damaged copy of the slime, with a half-transparent pixel, a magenta speck in the corner and an off-palette red pixel:

```bash
$ mode8 lint drafts/slime_messy.png --palette nes_master_gothic
{"ok": true, "file": "drafts/slime_messy.png", "size": [24, 20], "pass": false, "errors": [{"rule": "alpha", "msg": "1 semi-transparent pixels: (9,3)", "pixels": [[9, 3]], "pixel_count": 1}, {"rule": "palette", "msg": "2 off-palette colors (#c828c8, #fa0a0a), 2 px: (0,0) (12,12)", "pixels": [[0, 0], [12, 12]], "pixel_count": 2}], "warnings": [{"rule": "stray", "msg": "1 detached pixel(s): (0,0)", "pixels": [[0, 0]], "pixel_count": 1}], "metrics": {"opaque_pixels": 293, "colors": 7, "components": 2}}
$ mode8 lint drafts/slime_messy.png --palette nes_master_gothic --fix --out drafts/slime_fixed.png
{"ok": true, "file": "drafts/slime_fixed.png", "size": [24, 20], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 292, "colors": 5, "components": 1}, "fixed": {"alpha_binarized": 1, "stray_removed": 1, "palette_snapped": 1, "interior_black_fixed": 0, "outline_added": 0}}
```

![The damaged slime and the fixed result at 8x: the corner speck is gone and the red pixel is snapped back onto the palette](../images/quality-checks/lint-fix.png)

The walk frame from above needs `--check-interior-black` as well, so `--fix` also recolors its inside-the-body black:

```bash
$ mode8 lint anim/hero/hero_walk_2.png --palette nes_master_gothic --check-interior-black --fix --out scratch/hero_walk_2_fixed.png
{"ok": true, "file": "scratch/hero_walk_2_fixed.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 459, "colors": 5, "components": 1, "interior_black_pixels": 0}, "fixed": {"alpha_binarized": 0, "stray_removed": 0, "palette_snapped": 0, "interior_black_fixed": 18, "outline_added": 0}}
```

> [!WARNING]
> Without `--out`, `--fix` rewrites the sprite **in place**. Write to a new file, look at it, and only then replace the original, especially for masters that frames were already built from.

`--fix` repairs pixels, not design: a sprite facing the wrong way or failing its draft still needs a human, or another round of [generation](generating-sprites.md).

## Lint a whole folder with verify

`mode8 verify --assets-dir DIR` lints every PNG in a folder and all its subfolders, and fails if any of them fails. Pointed at the whole `assets` folder of the starter, it checks every master, draft and frame:

```bash
$ mode8 verify --assets-dir assets --palette nes_master_gothic
{"ok": true, "assets_checked": 33, "assets_pass": true, "failed_assets": [], "pass": true}
```

Failing files are listed with their errors under `failed_assets`. Other options:

- `--exclude '*_sheet.png,*_atlas.png'` skips files by name or relative path pattern; skipped files are listed under `excluded`.
- `--check-interior-black` applies that rule to every file.
- `--check-anim` also checks animation stability in each frame subfolder; see [Animation](animation.md).
- `--godot-project DIR` (with `--probe-scene`, `--max-dx` and `--godot-bin`) runs a headless Godot 4 probe scene that reports sprite-to-actor drift.

A run that finds nothing to check is an error rather than a silent pass, so a typo in a CI script can't hide a broken asset:

```bash
$ mode8 verify --assets-dir emptydir --palette nes_master_gothic
{"ok": false, "error": {"type": "InputError", "msg": "nothing to verify: no PNG found under emptydir; point assets_dir at the folder holding the exported sprites (e.g. <project>/assets)", "param": "assets_dir", "path": "emptydir"}}
```

## Advisory quality checks

Add `--quality` to `lint` or `verify` for three craft checks:

| Rule | Flags |
|---|---|
| `orphan_pixels` | Single pixels with no same-colored neighbor: noise from diffusion or stray strokes |
| `jaggies` | Uneven staircase steps along the outer silhouette |
| `ramp_harmony` | Muddy or broken shading ramps: near-duplicate colors and steps too small to read |

```bash
$ mode8 lint assets/slime/master.png --quality --quality-rules orphan_pixels
{"ok": true, ..., "pass": true, ..., "quality": {"pass": false, "score": 8.983, "score_experimental": true, "rules": ["orphan_pixels"], "size": [24, 20], "issues": [{"rule": "orphan_pixels", "severity": "warn", "msg": "4 orphan pixel(s) (1.7% of non-black pixels) have no same-color neighbour", "count": 4, "pixels": [[3, 11], [9, 11], [14, 11], [20, 11]]}], "metrics": {"orphan_pixels": 4, "orphan_ratio": 0.0169, ...}}}
```

The command still exits `0`: the lint `pass` is `true`, and the quality result has its own `quality.pass`. Every issue lists its pixels, so you can jump straight to them in [Studio](studio.md), which has a matching *Quality checks* toggle. Judge by eye: these four orphans sit in one row of the slime and may well be a deliberate sparkle.

`--quality-rules` picks a subset (it implies `--quality`). `--quality-strict` makes quality warnings fail the command; use it only when you want a hard craft gate:

```bash
$ mode8 lint assets/slime/master.png --quality-strict
{"ok": true, ..., "pass": true, ..., "quality": {"pass": false, "score": 8.983, ..., "issues": [{"rule": "orphan_pixels", ...}], ...}}
```

The lint `pass` is still `true`, but the command exits `1`.

### Ramps

`ramp_harmony` grades only the colors the sprite actually uses, so linting against a big bundled palette gives the same verdict as linting without one:

```bash
$ mode8 lint assets/hero/master.png --quality
{"ok": true, ..., "quality": {"pass": true, "score": 8.923, ..., "issues": [], "metrics": {"orphan_pixels": 2, "orphan_ratio": 0.0054, "jaggy_kinks": 2, "ramp_count": 4, "ramp_issues": 0, ...}}}
$ mode8 lint assets/hero/master.png --palette nes_master_gothic --quality
{"ok": true, ..., "quality": {"pass": true, "score": 8.923, ..., "issues": [], "metrics": {"orphan_pixels": 2, "orphan_ratio": 0.0054, "jaggy_kinks": 2, "ramp_count": 4, "ramp_issues": 0, ...}}}
```

A warning from it is about your shading, not about the palette you picked.

### The score

`score` (0 to 10) is a rough summary of the issues. It is **experimental** (`score_experimental: true`): its weighting may change in any release, so don't gate builds on it. The individual `metrics` and `issues` are stable. See [Stability and Versioning](../reference/stability-and-versioning.md).

## See also

- [Generating Sprites](generating-sprites.md): `gen` and `inpaint` lint every candidate for you
- [Animation](animation.md): `verify --check-anim`, grounded and airborne frames
- [Output Envelope](../reference/output-envelope.md): `ok`, `pass` and exit codes
- [Agents and MCP](agents-and-mcp.md): how an agent should react to a failed check
- [CLI Reference](../reference/cli.md)
